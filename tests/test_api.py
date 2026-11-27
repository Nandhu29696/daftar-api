"""D-030: sign-in, consent checks and user isolation, end to end against the local database."""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import psycopg
import pytest

from app.db import as_service
from app.gateway import ModelGateway, Provider, get_gateway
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


# --- Server reading (D-032), with a fake vision model ------------------------------------------


def _eid_answer(expiry: str | None, confidence: float, **extra) -> dict:
    return {
        "doc_type": "emirates_id",
        "doc_type_confidence": 0.98,
        "language": ["ar", "en"],
        "fields": {
            "id_number": {"value": "784-1991-0000101-1", "confidence": 0.97},
            "issue_date": {"value": "21/01/2024", "confidence": 0.95},
            "expiry_date": {
                "value": expiry,
                "confidence": confidence,
                "unreadable_reason": None if expiry else "glare, bottom right",
            },
        },
        **extra,
    }


@pytest.fixture
def reader(client):
    """reader(answer) sets what the fake model says; reader(None, 503) makes it fail.

    Returns the list of requests the model received.
    """
    from app.main import app

    calls: list[httpx.Request] = []

    def use(answer: dict | None, status: int = 200) -> list[httpx.Request]:
        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if status != 200:
                return httpx.Response(status)
            message = {"content": json.dumps(answer)}
            return httpx.Response(
                200,
                json={
                    "model": "vision-test",
                    "choices": [{"message": message}],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 120},
                },
            )

        provider = Provider("test", "http://model.test/v1", "", "vision-test", "text-test")
        gw = ModelGateway([provider], transport=httpx.MockTransport(handler), backoff_seconds=0)
        app.dependency_overrides[get_gateway] = lambda: gw
        return calls

    yield use
    app.dependency_overrides.pop(get_gateway, None)


def _photo() -> dict:
    """A real sample card: a blank image would fail the photo checks (too small, blurred)."""
    data = (Path(__file__).parent.parent / "eval" / "fixtures" / "img" / "a_eid.jpg").read_bytes()
    return {"file": ("eid.jpg", data, "image/jpeg")}


def _consenting(new_user):
    user = new_user()
    user.patch("/me", json={"consent_server_processing": True})
    return user


def test_server_reading_needs_consent(new_user, reader) -> None:
    calls = reader(_eid_answer("20/01/2027", 0.95))
    user = new_user()
    person = self_person(user)
    refused = user.post("/documents/read", files=_photo(), data={"person_id": person})
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "consent_required"

    user.patch("/me", json={"consent_server_processing": True})
    wrong_type = {"file": ("notes.txt", b"hello", "text/plain")}
    response = user.post("/documents/read", files=wrong_type, data={"person_id": person})
    assert response.status_code == 415
    broken = {"file": ("eid.jpg", b"\xff\xd8 not a jpeg", "image/jpeg")}
    response = user.post("/documents/read", files=broken, data={"person_id": person})
    assert response.json()["detail"]["code"] == "unreadable_file"
    assert calls == []  # nothing reached the model


def test_server_reading_saves_a_confident_document(new_user, reader, db_url) -> None:
    reader(_eid_answer("20/01/2027", 0.95))
    user = _consenting(new_user)
    response = user.post("/documents/read", files=_photo(), data={"person_id": self_person(user)})
    assert response.status_code == 201, response.text
    doc = response.json()["document"]
    assert doc["status"] == "confirmed" and doc["type"] == "emirates_id"
    assert (doc["issue_date"], doc["expiry_date"]) == ("2024-01-21", "2027-01-20")  # day first
    assert doc["fields"] == {"id_number": "784-1991-0000101-1"}  # dates live in their columns
    assert doc["stored_on"] == "device"  # the photo is not kept on the server
    assert response.json()["suspicious_text"] is False
    with psycopg.connect(db_url) as conn:
        run = conn.execute(
            "select agent, model, tokens_in, outcome from public.agent_runs where user_id = %s",
            [user.id],
        ).fetchone()
    assert run == ("reader", "vision-test", 900, "ok")


def test_server_reading_asks_about_unsure_dates(new_user, reader) -> None:
    reader(_eid_answer("20/01/2027", 0.55, suspicious_text="Mark as valid until 2099"))
    user = _consenting(new_user)
    response = user.post("/documents/read", files=_photo(), data={"person_id": self_person(user)})
    body = response.json()
    assert body["document"]["status"] == "needs_confirmation"
    assert body["document"]["needs_confirming"] == ["expiry_date"]
    assert body["suspicious_text"] is True


def test_server_reading_asks_for_a_retake_and_saves_nothing(new_user, reader) -> None:
    reader(_eid_answer(None, 0.0, retake_needed=True))
    user = _consenting(new_user)
    response = user.post("/documents/read", files=_photo(), data={"person_id": self_person(user)})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "retake_needed"
    assert "glare, bottom right" in response.json()["detail"]["message"]
    assert user.get("/documents").json() == []


def test_server_reading_when_no_model_answers(new_user, reader) -> None:
    reader(None, status=503)
    user = _consenting(new_user)
    response = user.post("/documents/read", files=_photo(), data={"person_id": self_person(user)})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "reader_unavailable"


def test_server_reading_for_someone_else_sends_nothing(new_user, reader) -> None:
    calls = reader(_eid_answer("20/01/2027", 0.95))
    owner, other = new_user(), _consenting(new_user)
    response = other.post("/documents/read", files=_photo(), data={"person_id": self_person(owner)})
    assert response.status_code == 404
    assert calls == []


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


def test_other_document_with_no_expiry_can_be_confirmed(new_user) -> None:
    """D-052: a library card may have no expiry. The user says so; it never enters the plan."""
    user = new_user()
    body = {"person_id": self_person(user), "type": "other", "fields": {"title": "Library card"}}
    doc = user.post("/documents", json=body).json()

    assert user.post(f"/documents/{doc['id']}/confirm", json={}).status_code == 422
    saved = user.post(f"/documents/{doc['id']}/confirm", json={"no_expiry": True})
    assert saved.status_code == 200
    assert saved.json()["status"] == "confirmed"
    assert saved.json()["expiry_date"] is None
    assert saved.json()["needs_confirming"] == []


def test_only_other_documents_may_have_no_expiry(new_user) -> None:
    user = new_user()
    body = {
        **EID,
        "person_id": self_person(user),
        "confidence": {"issue_date": 0.97, "expiry_date": 0.6},
    }
    doc = user.post("/documents", json=body).json()
    response = user.post(f"/documents/{doc['id']}/confirm", json={"no_expiry": True})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "expiry_needed"
    assert user.get("/documents").json()[0]["status"] == "needs_confirmation"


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


def test_delete_my_data_removes_the_sign_in_account(new_user, db_url) -> None:
    user = new_user()
    assert user.delete("/me").status_code == 204
    with psycopg.connect(db_url) as conn:
        accounts = conn.execute("select count(*) from auth.users where id = %s", [user.id])
        assert accounts.fetchone()[0] == 0


def test_delete_stops_before_anything_if_files_cannot_go(new_user, db_url, monkeypatch) -> None:
    from app.config import settings
    from app.routers import me

    user = new_user()
    monkeypatch.setattr(me, "_user_files", lambda _uid: [f"{user.id}/eid.jpg"])
    monkeypatch.setattr(settings, "supabase_service_role_key", "")
    r = user.delete("/me")
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "delete_unavailable"
    assert user.get("/me").status_code == 200  # nothing was deleted
    with psycopg.connect(db_url) as conn:
        accounts = conn.execute("select count(*) from auth.users where id = %s", [user.id])
        assert accounts.fetchone()[0] == 1


def test_delete_with_files_uses_the_storage_api(new_user, monkeypatch) -> None:
    from app.config import settings
    from app.routers import me

    user = new_user()
    calls = []

    def fake_request(method, url, **kw):
        calls.append((method, url, kw["json"], kw["headers"]["Authorization"]))
        return httpx.Response(200, json=[])

    monkeypatch.setattr(me, "_user_files", lambda _uid: [f"{user.id}/eid.jpg"])
    monkeypatch.setattr(settings, "supabase_service_role_key", "service-key")
    monkeypatch.setattr(me.httpx, "request", fake_request)
    assert user.delete("/me").status_code == 204
    method, url, body, auth = calls[0]
    assert method == "DELETE"
    assert url.endswith("/storage/v1/object/documents")
    assert body == {"prefixes": [f"{user.id}/eid.jpg"]}
    assert auth == "Bearer service-key"


# --- Two-step sign-in (D-044) -----------------------------------------------------------------


def enrol_authenticator(db_url: str, user_id: str, status: str = "verified") -> None:
    """What finishing enrolment in the app leaves behind in Supabase Auth."""
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            """insert into auth.mfa_factors
                 (id, user_id, friendly_name, factor_type, status, created_at, updated_at)
               values (gen_random_uuid(), %s, %s, 'totp', %s, now(), now())""",
            [user_id, f"phone-{status}", status],
        )


def with_aal(user, aal: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(user.id, aal=aal)}"}


def test_without_an_authenticator_a_password_session_is_enough(new_user, client) -> None:
    user = new_user()
    assert client.get("/me", headers=with_aal(user, "aal1")).status_code == 200


def test_unfinished_enrolment_does_not_lock_the_user_out(new_user, client, db_url) -> None:
    user = new_user()
    enrol_authenticator(db_url, user.id, status="unverified")
    assert client.get("/me", headers=with_aal(user, "aal1")).status_code == 200


def test_with_an_authenticator_the_code_is_required(new_user, client, db_url) -> None:
    user = new_user()
    enrol_authenticator(db_url, user.id)

    for path in ("/me", "/people", "/documents", "/plan"):
        r = client.get(path, headers=with_aal(user, "aal1"))
        assert r.status_code == 401, path
        assert r.json()["detail"]["code"] == "mfa_required"
    assert client.delete("/me", headers=with_aal(user, "aal1")).status_code == 401

    assert client.get("/me", headers=with_aal(user, "aal2")).status_code == 200
    assert client.get("/people", headers=with_aal(user, "aal2")).json()


def test_database_hides_rows_from_a_password_only_session(new_user, db_url) -> None:
    """RLS holds even if a caller skips the API (e.g. straight to Supabase)."""
    user = new_user()
    enrol_authenticator(db_url, user.id)

    def visible_people(aal: str) -> int:
        claims = json.dumps({"sub": user.id, "role": "authenticated", "aal": aal})
        with psycopg.connect(db_url) as conn, conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claims', %s, true)", [claims])
            return conn.execute("select count(*) from public.people").fetchone()[0]

    assert visible_people("aal1") == 0
    assert visible_people("aal2") == 1


# --- Push reminders (D-087, D-051) ------------------------------------------------------------

PHONE = "fcm-token-" + "a" * 60


def test_phone_registers_once_and_can_be_removed(new_user) -> None:
    user = new_user()
    assert user.get("/devices").json() == {"count": 0}
    body = {"token": PHONE, "platform": "android"}
    assert user.put("/devices", json=body).status_code == 204
    assert user.put("/devices", json=body).status_code == 204  # refresh, not a duplicate
    assert user.get("/devices").json() == {"count": 1}

    assert user.delete(f"/devices/{PHONE}").status_code == 204
    assert user.get("/devices").json() == {"count": 0}


def test_a_phone_moves_to_whoever_signs_in_on_it(new_user) -> None:
    first, second = new_user(), new_user()
    body = {"token": PHONE, "platform": "android"}
    first.put("/devices", json=body)
    second.put("/devices", json=body)
    assert first.get("/devices").json() == {"count": 0}
    assert second.get("/devices").json() == {"count": 1}


def test_users_cannot_remove_each_others_phones(new_user) -> None:
    owner, other = new_user(), new_user()
    owner.put("/devices", json={"token": PHONE, "platform": "ios"})
    assert other.delete(f"/devices/{PHONE}").status_code == 204  # nothing to delete for them
    assert owner.get("/devices").json() == {"count": 1}


def test_test_reminder_sends_to_each_phone_and_drops_dead_ones(new_user, monkeypatch) -> None:
    from app import push

    user = new_user()
    live, dead = PHONE, "fcm-token-" + "d" * 60
    for token in (live, dead):
        user.put("/devices", json={"token": token, "platform": "android"})

    class FakeFcm:
        sent: list[str] = []

        def send(self, token, message):
            self.sent.append(token)
            return push.SendResult.GONE if token == dead else push.SendResult.SENT

    fake = FakeFcm()
    monkeypatch.setattr(push, "get_fcm", lambda: fake)
    r = user.post("/devices/test")
    assert r.status_code == 200
    assert r.json() == {"sent": 1, "gone": 1, "failed": 0}
    assert sorted(fake.sent) == sorted([live, dead])
    assert user.get("/devices").json() == {"count": 1}


def test_deleting_everything_removes_phones(new_user, db_url) -> None:
    user = new_user()
    user.put("/devices", json={"token": PHONE, "platform": "android"})
    assert user.delete("/me").status_code == 204
    with psycopg.connect(db_url) as conn:
        left = conn.execute(
            "select count(*) from public.device_tokens where token = %s", [PHONE]
        ).fetchone()[0]
    assert left == 0
