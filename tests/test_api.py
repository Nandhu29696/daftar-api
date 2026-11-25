"""D-030: sign-in, consent checks and user isolation, end to end against the local database."""

from __future__ import annotations

import time

import psycopg
import pytest

from app.db import as_service
from tests.conftest import TEST_JWT_SECRET, make_token

EID = {
    "type": "emirates_id",
    "fields": {"id_number": "784-1991-0000101-1"},
    "issue_date": "2024-01-21",
    "expiry_date": "2027-01-20",
    "confidence": {"issue_date": 0.97, "expiry_date": 0.95},
}


def self_person(user) -> str:
    return next(p["id"] for p in user.get("/people").json() if p["relation"] == "self")


# --- Sign-in -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer not-a-token"},
        {"Authorization": f"Bearer {make_token('u', exp=int(time.time()) - 10)}"},
        {"Authorization": f"Bearer {make_token('u', aud='someone-else')}"},
        {"Authorization": f"Bearer {make_token('u', role='anon')}"},
    ],
    ids=["missing", "garbage", "expired", "wrong-audience", "anon-role"],
)
def test_requests_without_a_valid_sign_in_are_refused(client, headers) -> None:
    response = client.get("/me", headers=headers)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"


def test_token_signed_with_another_secret_is_refused(client) -> None:
    import jwt

    forged = jwt.encode(
        {"sub": "u", "aud": "authenticated", "role": "authenticated", "exp": time.time() + 60},
        "a-different-secret-that-is-also-long-enough!!",
        algorithm="HS256",
    )
    assert TEST_JWT_SECRET not in forged
    assert client.get("/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


# --- Profile and consent -----------------------------------------------------------------------


def test_new_user_starts_with_no_consents(new_user) -> None:
    me = new_user().get("/me").json()
    assert me["consent_server_processing"] is False
    assert me["consent_family_data"] is False
    assert me["consent_updated_at"] is None


def test_changing_a_consent_records_when(new_user) -> None:
    user = new_user()
    me = user.patch("/me", json={"consent_family_data": True, "language": "ar"}).json()
    assert me["consent_family_data"] is True and me["language"] == "ar"
    assert me["consent_updated_at"] is not None


def test_user_cannot_make_themselves_a_judge_account(new_user, db_url) -> None:
    user = new_user()
    user.patch("/me", json={"is_judge_account": True})
    with psycopg.connect(db_url) as conn:
        flag = conn.execute(
            "select is_judge_account from public.users where id = %s", [user.id]
        ).fetchone()[0]
    assert flag is False


def test_family_member_needs_consent(new_user) -> None:
    user = new_user()
    refused = user.post("/people", json={"name": "Arjun", "relation": "child"})
    assert refused.status_code == 403
    assert refused.json()["detail"] == {
        "code": "consent_required",
        "consent": "family_data",
        "message": refused.json()["detail"]["message"],
    }
    user.patch("/me", json={"consent_family_data": True})
    added = user.post("/people", json={"name": "Arjun", "relation": "child"})
    assert added.status_code == 201
    assert [p["relation"] for p in user.get("/people").json()] == ["self", "child"]


def test_server_reading_needs_consent(new_user) -> None:
    user = new_user()
    person = self_person(user)
    upload = {"file": ("eid.jpg", b"\xff\xd8\xff fake jpeg", "image/jpeg")}
    refused = user.post("/documents/read", files=upload, data={"person_id": person})
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "consent_required"

    user.patch("/me", json={"consent_server_processing": True})
    wrong_type = {"file": ("notes.txt", b"hello", "text/plain")}
    assert (
        user.post("/documents/read", files=wrong_type, data={"person_id": person}).status_code
        == 415
    )
    accepted = user.post("/documents/read", files=upload, data={"person_id": person})
    assert accepted.status_code == 501  # Reader agent arrives in D-032
    assert accepted.json()["detail"]["code"] == "reader_not_ready"


# --- Documents ---------------------------------------------------------------------------------


def test_confident_document_is_confirmed(new_user) -> None:
    user = new_user()
    doc = user.post("/documents", json={**EID, "person_id": self_person(user)})
    assert doc.status_code == 201
    assert doc.json()["status"] == "confirmed"
    assert doc.json()["needs_confirming"] == []


def test_unsure_expiry_date_must_be_confirmed(new_user) -> None:
    user = new_user()
    body = {
        **EID,
        "person_id": self_person(user),
        "confidence": {"issue_date": 0.97, "expiry_date": 0.6},
    }
    doc = user.post("/documents", json=body).json()
    assert doc["status"] == "needs_confirmation"
    assert doc["needs_confirming"] == ["expiry_date"]

    confirmed = user.post(f"/documents/{doc['id']}/confirm", json={"expiry_date": "2027-01-21"})
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["expiry_date"] == "2027-01-21"


def test_missing_expiry_date_is_never_guessed(new_user) -> None:
    user = new_user()
    body = {"person_id": self_person(user), "type": "other", "fields": {"title": "Library card"}}
    doc = user.post("/documents", json=body).json()
    assert doc["status"] == "needs_confirmation"
    assert doc["expiry_date"] is None
    assert doc["needs_confirming"] == ["expiry_date"]


def test_users_cannot_see_or_change_each_others_documents(new_user) -> None:
    alice, badr = new_user(), new_user()
    doc = alice.post("/documents", json={**EID, "person_id": self_person(alice)}).json()

    assert badr.get("/documents").json() == []
    stolen = badr.post(f"/documents/{doc['id']}/confirm", json={"expiry_date": "2099-12-31"})
    assert stolen.status_code == 404
    planted = badr.post("/documents", json={**EID, "person_id": self_person(alice)})
    assert planted.status_code == 403
    assert alice.get("/documents").json()[0]["expiry_date"] == "2027-01-20"


# --- Plan and approvals ------------------------------------------------------------------------


def seed_plan(user_id: str) -> list[str]:
    """What the Planner will write (D-035): a proposed plan with two actions."""
    with as_service("agent:planner") as conn:
        plan_id = conn.execute(
            """insert into public.plans (user_id, status, summary)
               values (%s, 'proposed', %s) returning id""",
            [user_id, "Renew your visa first, then your Emirates ID."],
        ).fetchone()["id"]
        return [
            conn.execute(
                """insert into public.actions (plan_id, step_order, kind, title)
                   values (%s, %s, %s, %s) returning id""",
                [plan_id, order, kind, title],
            ).fetchone()["id"]
            for order, kind, title in [
                (1, "calendar_event", "Start residence visa renewal"),
                (2, "reminder", "Emirates ID follows the visa"),
            ]
        ]


def test_no_plan_yet(new_user) -> None:
    assert new_user().get("/plan").json() is None


def test_approve_and_reject_actions(new_user, db_url) -> None:
    user = new_user()
    first, second = (str(a) for a in seed_plan(user.id))

    plan = user.get("/plan").json()
    assert [a["status"] for a in plan["actions"]] == ["proposed", "proposed"]

    approved = user.post(f"/actions/{first}/approve").json()
    assert approved["status"] == "approved" and approved["approved_at"]
    rejected = user.post(f"/actions/{second}/reject").json()
    assert rejected["status"] == "rejected" and rejected["rejected_at"]

    again = user.post(f"/actions/{first}/approve")
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "already_decided"

    with psycopg.connect(db_url) as conn:
        logged = conn.execute(
            """select actor, details->>'status_to' from public.audit_log
               where target_table = 'actions' and target_id = %s and action = 'update'""",
            [first],
        ).fetchall()
    assert logged == [("user", "approved")]


def test_users_cannot_see_or_approve_each_others_plans(new_user) -> None:
    alice, badr = new_user(), new_user()
    (action, _) = seed_plan(alice.id)
    assert badr.get("/plan").json() is None
    assert badr.post(f"/actions/{action}/approve").status_code == 404
    assert alice.get("/plan").json()["actions"][0]["status"] == "proposed"


def test_unknown_ids_are_not_found(new_user) -> None:
    user = new_user()
    assert user.post("/actions/not-a-uuid/approve").status_code == 422
    assert user.post("/actions/00000000-0000-0000-0000-000000000000/approve").status_code == 404


# --- One-tap delete ----------------------------------------------------------------------------


def test_delete_my_data_removes_everything(new_user, db_url) -> None:
    user = new_user()
    user.post("/documents", json={**EID, "person_id": self_person(user)})
    seed_plan(user.id)

    assert user.delete("/me").status_code == 204
    assert user.get("/me").status_code == 404
    with psycopg.connect(db_url) as conn:
        left = conn.execute(
            """select (select count(*) from public.people where owner_user_id = %(u)s)
                    + (select count(*) from public.plans where user_id = %(u)s)""",
            {"u": user.id},
        ).fetchone()[0]
        logged = conn.execute(
            "select count(*) from public.audit_log where user_id = %s and action = 'delete_all'",
            [user.id],
        ).fetchone()[0]
    assert left == 0
    assert logged == 1  # the deletion itself is kept as evidence
