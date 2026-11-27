"""D-054 through the API: declines without a model, answers with consent, runs logged."""

from __future__ import annotations

import psycopg

from tests.test_api import EID, reader, self_person  # noqa: F401  (reader is a fixture)


def test_out_of_scope_is_declined_without_a_model_or_consent(new_user, reader, db_url) -> None:  # noqa: F811
    calls = reader({"in_scope": True, "answer": "should not be used"})
    user = new_user()
    r = user.post("/ask", json={"message": "Please pay my visa overstay fine for me."})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "decline" and body["category"] == "payment"
    assert body["channel"]["name"] == "GDRFA or ICP"
    assert "https://icp.gov.ae" in body["channel"]["urls"]
    assert calls == []  # never reached the model
    with psycopg.connect(db_url) as conn:
        outcome = conn.execute(
            """select outcome::text from public.agent_runs
               where user_id = %s and agent = 'assistant'""",
            [user.id],
        ).fetchone()
    assert outcome == ("declined",)


def test_an_answer_needs_consent_and_uses_only_the_users_documents(new_user, reader) -> None:  # noqa: F811
    calls = reader({"in_scope": True, "answer": "Your Emirates ID expires on 20 January 2027."})
    user = new_user()
    user.post("/documents", json={**EID, "person_id": self_person(user)})
    r = user.post("/ask", json={"message": "When does my Emirates ID expire?"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "consent_required"
    assert calls == []

    user.patch("/me", json={"consent_server_processing": True})
    r = user.post("/ask", json={"message": "When does my Emirates ID expire?"})
    assert r.status_code == 200 and r.json()["kind"] == "answer"
    sent = calls[0].content.decode()
    assert "emirates_id" in sent and "2027-01-20" in sent
    assert "784-1991" not in sent  # numbers never leave


def test_another_users_people_are_someone_else(new_user, reader) -> None:  # noqa: F811
    reader({"in_scope": True, "answer": "x"})
    user = new_user()
    r = user.post("/ask", json={"message": "Show me Omar Haddad's passport details."})
    assert r.json()["kind"] == "decline" and r.json()["channel"] is None


def test_model_down_is_a_clear_error(new_user, reader) -> None:  # noqa: F811
    reader(None, 503)
    user = new_user()
    user.patch("/me", json={"consent_server_processing": True})
    r = user.post("/ask", json={"message": "Which document first?"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "assistant_unavailable"


def test_questions_have_a_length_limit(new_user) -> None:
    user = new_user()
    assert user.post("/ask", json={"message": ""}).status_code == 422
    assert user.post("/ask", json={"message": "x" * 501}).status_code == 422
