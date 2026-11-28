"""Planner agent (D-035): code owns order, dates and which actions exist; the model only words."""

from __future__ import annotations

import json
from datetime import date, timedelta

import psycopg
import pytest

from app.agents import planner
from app.agents.planner import PlannerOutput, build_actions, fallback_wording, word_plan
from app.agents.planner_core import build_plan
from app.agents.schemas import DocType, DocumentFacts, Rule
from app.gateway import GatewayError, GatewayResult

TODAY = date(2026, 12, 20)
RULES = [
    Rule(
        doc_type=DocType.EMIRATES_ID,
        depends_on=[DocType.RESIDENCE_VISA],
        renew_window_days=30,
        verified=True,
    ),
    Rule(
        doc_type=DocType.RESIDENCE_VISA,
        depends_on=[DocType.PASSPORT, DocType.HEALTH_INSURANCE],
        renew_window_days=30,
        verified=True,
    ),
    Rule(doc_type=DocType.PASSPORT, renew_window_days=180, min_validity_days=180, verified=True),
    Rule(doc_type=DocType.HEALTH_INSURANCE, renew_window_days=30, verified=True),
]


def facts() -> list[DocumentFacts]:
    def doc(doc_id: str, doc_type: DocType, expiry: date) -> DocumentFacts:
        return DocumentFacts(
            document_id=doc_id, person_id="p", doc_type=doc_type, expiry_date=expiry
        )

    return [
        doc("eid", DocType.EMIRATES_ID, date(2027, 1, 20)),
        doc("visa", DocType.RESIDENCE_VISA, date(2027, 1, 15)),
        doc("pp", DocType.PASSPORT, date(2030, 5, 1)),
        doc("ins", DocType.HEALTH_INSURANCE, date(2027, 6, 30)),
    ]


class FakeGateway:
    """Answers like the planner prompt asks, plus mistakes that code must ignore."""

    def __init__(self, *, fail: bool = False, drop_step: bool = False):
        self.fail, self.drop_step, self.calls = fail, drop_step, 0

    def chat_json(self, task, messages, model_cls):
        self.calls += 1
        if self.fail:
            raise GatewayError("down", [])
        steps = json.loads(messages[1]["content"])["steps"]
        if self.drop_step:
            steps = steps[:-1]
        out = {
            "summary": "Renew your visa first, then your Emirates ID.",
            "steps": [
                {
                    "order": s["order"],
                    "title": f"Renew the {s['doc_type']}",
                    "why_this_order": "Because the rules say so.",
                    "checklist": ["Passport", "Photo"],
                    "actions": [
                        {"kind": "calendar_event", "title": "Start it"},
                        {"kind": "draft_message", "to": "hr", "subject": "Visa", "body": "Hi HR"},
                        {"kind": "draft_message", "to": "landlord", "body": "not for this step"},
                    ],
                }
                for s in steps
            ],
            "questions": [],
        }
        result = GatewayResult(
            text="",
            provider="fake",
            model="fake-planner",
            tokens_in=10,
            tokens_out=20,
            latency_ms=5,
        )
        return model_cls.model_validate(out), result


# --- Without a database ------------------------------------------------------------------------


def test_order_comes_from_the_rules() -> None:
    plan = build_plan(facts(), RULES, TODAY)
    assert plan.order == ["residence_visa", "emirates_id"]


def test_code_decides_actions_and_dates() -> None:
    plan = build_plan(facts(), RULES, TODAY)
    words, _, source = word_plan(plan, "en", FakeGateway())
    assert source == "model"
    actions = build_actions(plan, words)
    visa = [a for a in actions if a["payload"]["doc_type"] == "residence_visa"]
    assert [a["kind"] for a in visa] == [
        "calendar_event", "calendar_event", "reminder", "checklist", "draft_message",
    ]  # fmt: skip
    assert visa[0]["payload"]["date"] == "2026-12-20"  # start_by, never before today
    assert visa[2]["payload"]["date"] == "2027-01-08"  # 7 days before expiry
    assert visa[4]["payload"]["to"] == "hr"
    eid = [a for a in actions if a["payload"]["doc_type"] == "emirates_id"]
    # No HR or landlord draft for the Emirates ID, whatever the model proposed.
    assert "draft_message" not in [a["kind"] for a in eid]


def test_appointments_say_when_to_book_with_official_links() -> None:
    """E-013: medical fitness with the visa, fingerprints with the Emirates ID. The user books."""
    plan = build_plan(facts(), RULES, TODAY)
    words, _, _ = word_plan(plan, "en", FakeGateway())
    booked = {
        a["payload"]["appointment"]: a
        for a in build_actions(plan, words)
        if a["payload"].get("appointment")
    }
    fitness, prints = booked["medical_fitness"], booked["biometrics"]
    assert fitness["payload"]["doc_type"] == "residence_visa"
    assert fitness["payload"]["date"] == "2026-12-20"  # with the start of the renewal
    assert prints["payload"]["doc_type"] == "emirates_id"
    for appt in booked.values():
        assert appt["kind"] == "calendar_event"
        assert all(".gov.ae" in link["url"] for link in appt["payload"]["links"])
    # Each appointment is its own action across replans, not the renewal's start entry.
    keys = {planner._action_key(a) for a in build_actions(plan, words)}
    assert len(keys) == len(build_actions(plan, words))


def test_model_that_changes_the_steps_is_overruled() -> None:
    plan = build_plan(facts(), RULES, TODAY)
    words, _, source = word_plan(plan, "en", FakeGateway(drop_step=True))
    assert source == "code"
    assert [s.order for s in words.steps] == [1, 2]


def test_model_down_still_gives_a_plan() -> None:
    plan = build_plan(facts(), RULES, TODAY)
    words, run, source = word_plan(plan, "en", FakeGateway(fail=True))
    assert (run, source) == (None, "code")
    assert words.summary.startswith("2 renewal(s) to plan. Start with the residence visa")
    assert len(build_actions(plan, words)) >= 2


def test_fallback_marks_unverified_rules() -> None:
    rules = [r.model_copy(update={"verified": False}) for r in RULES]
    plan = build_plan(facts(), rules, TODAY)
    assert "(rule not yet confirmed" in fallback_wording(plan).steps[0].why_this_order


def test_planner_output_rejects_overlong_text() -> None:
    with pytest.raises(ValueError):
        PlannerOutput(summary="x" * 900, steps=[])


# --- With the database ------------------------------------------------------------------------


def add_doc(user, doc_type: str, expiry: date) -> str:
    person = next(p["id"] for p in user.get("/people").json() if p["relation"] == "self")
    r = user.post(
        "/documents",
        json={
            "person_id": person,
            "type": doc_type,
            "fields": {},
            "issue_date": str(expiry - timedelta(365)),
            "expiry_date": str(expiry),
            "confidence": {"issue_date": 0.99, "expiry_date": 0.99},
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def calendar_steps(plan: dict) -> list[dict]:
    """The renewal's start entries (not its appointments, E-013)."""
    return [
        a
        for a in plan["actions"]
        if a["kind"] == "calendar_event" and not a["payload"].get("appointment")
    ]


def test_plan_is_written_in_rule_order_and_shown_to_the_user(new_user) -> None:
    user = new_user()
    add_doc(user, "emirates_id", date(2027, 1, 20))
    add_doc(user, "residence_visa", date(2027, 1, 15))
    add_doc(user, "passport", date(2030, 5, 1))
    add_doc(user, "health_insurance", date(2027, 6, 30))

    gw = FakeGateway()
    result = planner.plan_for_user(user.id, TODAY, gateway=gw)
    assert result.changed and result.worded_by == "model" and result.steps == 2

    plan = user.get("/plan").json()
    assert plan["status"] == "proposed"
    assert plan["summary"] == "Renew your visa first, then your Emirates ID."
    order = [a["payload"]["doc_type"] for a in calendar_steps(plan)]
    assert order == ["residence_visa", "emirates_id"]
    assert all(a["status"] == "proposed" for a in plan["actions"])

    again = planner.plan_for_user(user.id, TODAY, gateway=gw)
    assert not again.changed and gw.calls == 1  # nothing changed: no model call


def test_replanning_keeps_decisions_on_unchanged_actions(new_user, db_url) -> None:
    user = new_user()
    add_doc(user, "residence_visa", date(2027, 1, 15))
    eid = add_doc(user, "emirates_id", date(2027, 1, 20))
    add_doc(user, "passport", date(2030, 5, 1))
    add_doc(user, "health_insurance", date(2027, 6, 30))
    planner.plan_for_user(user.id, TODAY, gateway=FakeGateway())
    first = user.get("/plan").json()
    visa_start = calendar_steps(first)[0]
    assert visa_start["payload"]["doc_type"] == "residence_visa"
    assert user.post(f"/actions/{visa_start['id']}/approve").status_code == 200

    with psycopg.connect(db_url, autocommit=True) as conn:  # the Emirates ID date is corrected
        conn.execute("update public.documents set expiry_date = '2027-01-22' where id = %s", [eid])
    assert planner.plan_for_user(user.id, TODAY, gateway=FakeGateway()).changed

    second = user.get("/plan").json()
    assert second["id"] != first["id"]
    assert calendar_steps(second)[0]["status"] == "approved"
    with psycopg.connect(db_url) as conn:
        old = conn.execute("select status::text from public.plans where id = %s", [first["id"]])
        assert old.fetchone()[0] == "superseded"


def test_private_kinds_the_user_allows_go_ahead_but_messages_still_ask(new_user, db_url) -> None:
    """E-020: auto-approve covers reminders, checklists, calendar entries; never messages."""
    user = new_user()
    assert user.patch("/me", json={"auto_approve": ["draft_message"]}).status_code == 422
    me = user.patch("/me", json={"auto_approve": ["reminder", "checklist", "reminder"]}).json()
    assert me["auto_approve"] == ["checklist", "reminder"]
    add_doc(user, "residence_visa", date(2027, 1, 15))
    add_doc(user, "passport", date(2030, 5, 1))
    add_doc(user, "health_insurance", date(2027, 6, 30))
    planner.plan_for_user(user.id, TODAY, gateway=FakeGateway())

    status = {a["kind"]: a for a in user.get("/plan").json()["actions"]}
    assert status["reminder"]["status"] == "approved"
    assert status["reminder"]["payload"]["auto_approved"] is True
    assert status["checklist"]["status"] == "approved"
    assert status["calendar_event"]["status"] == "proposed"  # not allowed by this user
    assert status["draft_message"]["status"] == "proposed"
    feed = [e["text"] for e in user.get("/activity").json()]
    assert any(t.endswith("(allowed in your settings)") for t in feed)
    assert not any(t.startswith("You approved") for t in feed)

    with (
        psycopg.connect(db_url, autocommit=True) as conn,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        conn.execute(
            "update public.users set auto_approve = '{draft_message}' where id = %s", [user.id]
        )


def test_refresh_endpoint_plans_now(new_user, monkeypatch) -> None:
    monkeypatch.setattr(planner, "get_gateway", lambda: FakeGateway())
    monkeypatch.setattr("app.routers.plans.today_in_dubai", lambda: TODAY)
    user = new_user()
    add_doc(user, "health_insurance", date(2027, 1, 5))
    r = user.post("/plan/refresh")
    assert r.status_code == 200
    assert r.json()["actions"][0]["payload"]["doc_type"] == "health_insurance"


def test_watcher_plans_before_it_reminds(new_user) -> None:
    from app.agents import watcher

    user = new_user()
    add_doc(user, "health_insurance", date(2027, 1, 5))
    watcher.run_once(TODAY, fcm=None, user_ids=[user.id], gateway=FakeGateway())
    plan = user.get("/plan").json()
    assert plan["actions"][0]["payload"]["doc_type"] == "health_insurance"
