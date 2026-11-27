"""Judge account (D-049): sample data, password, reset, and it can't be deleted."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import psycopg
import pytest

from app import judge
from app.config import settings
from tests.conftest import make_token
from tests.test_planner import TODAY, FakeGateway

PASSWORD = "judge-test-password-123"  # noqa: S105 (test only)


@pytest.fixture
def judge_email(db_url, monkeypatch) -> Iterator[str]:
    email = f"judge-{uuid.uuid4()}@example.test"
    monkeypatch.setattr(settings, "judge_email", email)
    monkeypatch.setattr(settings, "judge_password", PASSWORD)
    yield email
    with psycopg.connect(db_url, autocommit=True) as conn:
        ids = [r[0] for r in conn.execute("select id from auth.users where email = %s", [email])]
        for user_id in ids:
            conn.execute("delete from auth.users where id = %s", [user_id])
            conn.execute("delete from public.users where id = %s", [user_id])


def password_ok(db_url, email: str, password: str) -> bool:
    with psycopg.connect(db_url) as conn:
        return conn.execute(
            """select encrypted_password = extensions.crypt(%s, encrypted_password)
               from auth.users where email = %s""",
            [password, email],
        ).fetchone()[0]


def test_reset_builds_the_sample_family_and_a_plan(judge_email, db_url, client) -> None:
    user_id = judge.reset_judge(TODAY, gateway=FakeGateway())
    assert password_ok(db_url, judge_email, PASSWORD)

    headers = {"Authorization": f"Bearer {make_token(user_id)}"}
    people = client.get("/people", headers=headers).json()
    assert sorted(p["name"] for p in people) == [
        "Aisha Rahman (sample)",
        "Mariam Rahman (sample)",
        "Yusuf Rahman (sample)",
    ]
    docs = client.get("/documents", headers=headers).json()
    assert len(docs) == 9
    assert all(d["status"] == "confirmed" for d in docs)
    plan = client.get("/plan", headers=headers).json()
    assert plan["status"] == "proposed" and plan["actions"]

    r = client.delete("/me", headers=headers)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "judge_account"


def test_reset_undoes_what_a_judge_changed(judge_email, db_url, client) -> None:
    user_id = judge.reset_judge(TODAY, plan=False)
    with psycopg.connect(db_url, autocommit=True) as conn:  # a judge changed things
        conn.execute("update auth.users set encrypted_password = 'x' where id = %s", [user_id])
        conn.execute(
            """insert into auth.mfa_factors
                 (id, user_id, friendly_name, factor_type, status, created_at, updated_at)
               values (gen_random_uuid(), %s, 'phone', 'totp', 'verified', now(), now())""",
            [user_id],
        )
        conn.execute(
            """delete from public.documents where person_id in
                 (select id from public.people where owner_user_id = %s)""",
            [user_id],
        )

    assert judge.reset_judge(TODAY, plan=False) == user_id  # same account
    assert password_ok(db_url, judge_email, PASSWORD)
    with psycopg.connect(db_url) as conn:
        factors = conn.execute(
            "select count(*) from auth.mfa_factors where user_id = %s", [user_id]
        ).fetchone()[0]
    assert factors == 0
    headers = {"Authorization": f"Bearer {make_token(user_id, aal='aal1')}"}
    assert len(client.get("/documents", headers=headers).json()) == 9


def test_reset_needs_a_strong_password(monkeypatch) -> None:
    monkeypatch.setattr(settings, "judge_email", "judge@example.test")
    monkeypatch.setattr(settings, "judge_password", "short")
    with pytest.raises(RuntimeError):
        judge.reset_judge(TODAY, plan=False)
