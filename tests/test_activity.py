"""E-011: the activity feed, as rules and through the API."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.activity import Event, collapse, from_audit, from_run
from tests.test_doer import make_plan

T0 = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)
DOC = uuid.uuid4()
ACT = uuid.uuid4()
DOCS = {DOC: {"type": "health_insurance", "status": "confirmed", "person": "Mariam Rahman",
              "is_self": False}}  # fmt: skip
ACTIONS = {ACT: {"title": "Renew Mariam's insurance"}}


def row(actor, action, table, target=None, details=None, at=T0):
    return {"actor": actor, "action": action, "target_table": table, "target_id": target,
            "details": details or {}, "created_at": at}  # fmt: skip


def text(r):
    e = from_audit(r, DOCS, ACTIONS)
    return e.text if e else None


def test_rows_become_plain_sentences_saying_who() -> None:
    assert text(row("user", "insert", "documents", DOC)) == "You added Mariam's health insurance"
    confirm = row("user", "update", "documents", DOC, {"changed_columns": ["expiry_date"]})
    assert text(confirm) == "You confirmed the dates on Mariam's health insurance"
    approve = {"status_from": "proposed", "status_to": "approved", "changed_columns": ["status"]}
    assert text(row("user", "update", "actions", ACT, approve)) == (
        "You approved: Renew Mariam's insurance"
    )
    done = {"status_to": "done", "changed_columns": ["status"]}
    assert text(row("agent:doer", "update", "actions", ACT, done)) == (
        "Daftar completed: Renew Mariam's insurance"
    )
    edit = {"changed_columns": ["payload"]}
    assert text(row("user", "update", "actions", ACT, edit)) == (
        "You edited: Renew Mariam's insurance"
    )
    consent = {"changed_columns": ["consent_server_processing", "consent_updated_at"]}
    assert text(row("user", "update", "users", None, consent)) == (
        "You changed your privacy permissions"
    )


def test_family_members_but_not_your_own_profile() -> None:
    kid, me = uuid.uuid4(), uuid.uuid4()
    people = {kid: {"name": "Mariam Rahman", "relation": "child"},
              me: {"name": "Aisha Rahman", "relation": "self"}}  # fmt: skip
    added = from_audit(row("user", "insert", "people", kid), DOCS, ACTIONS, people)
    assert added.text == "You added Mariam to your family"
    assert from_audit(row("user", "insert", "people", me), DOCS, ACTIONS, people) is None


def test_bookkeeping_is_left_out() -> None:
    assert text(row("user", "delete", "actions", ACT)) is None  # replans
    assert text(row("agent:planner", "update", "actions", ACT, {"changed_columns": ["x"]})) is None
    assert text(row("system:other", "insert", "documents", DOC)) is None


def test_bursts_collapse_into_one_line() -> None:
    proposed = [
        from_audit(row("agent:planner", "insert", "actions", uuid.uuid4(),
                       at=T0 + timedelta(seconds=i)), DOCS, ACTIONS)
        for i in range(17)
    ]  # fmt: skip
    resets = [
        from_audit(row("system:judge_reset", "insert", "documents", at=T0 - timedelta(hours=1)),
                   DOCS, ACTIONS)
        for _ in range(9)
    ]  # fmt: skip
    out = collapse([*proposed, *resets])
    assert [e.text for e in out] == [
        "Daftar proposed 17 steps for your approval",
        "Sample data was reset",
    ]
    # the same kind far apart in time stays separate
    late = Event(T0 + timedelta(hours=3), "daftar", "planned", "x", key=("planned",))
    early = Event(T0, "daftar", "planned", "x", key=("planned",))
    assert len(collapse([late, early])) == 2


def test_agent_runs_say_what_daftar_did_without_contents() -> None:
    read = from_run({"agent": "reader", "outcome": "ok", "latency_ms": 3200, "created_at": T0})
    assert read.text == "Daftar read a photo in 3 s" and read.who == "daftar"
    declined = from_run({"agent": "assistant", "outcome": "declined", "latency_ms": None,
                         "created_at": T0})  # fmt: skip
    assert declined.text == "Daftar declined a request outside what it does"
    assert from_run({"agent": "planner", "outcome": "ok", "created_at": T0}) is None


def test_activity_through_the_api(new_user) -> None:
    user, other = new_user(), new_user()
    acts = make_plan(user)
    user.post(f"/actions/{acts['calendar_event']['id']}/approve")
    user.post("/ask", json={"message": "Please pay my visa overstay fine for me."})

    events = user.get("/activity").json()
    texts = [e["text"] for e in events]
    assert texts[0] == "Daftar declined a request outside what it does"
    assert any(t.startswith("You approved: ") for t in texts)
    assert any(t.startswith("Daftar proposed ") and t.endswith("for your approval") for t in texts)
    assert "You added your residence visa" in texts
    assert all(e["who"] in ("you", "daftar", "system") for e in events)
    assert not any("784" in t for t in texts)  # no document numbers
    assert other.get("/activity").json() == []  # only your own
    assert len(user.get("/activity", params={"limit": 2}).json()) == 2
