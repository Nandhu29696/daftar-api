"""Doer agent (D-036): only approved actions are done; reminders go out on their day."""

from __future__ import annotations

from datetime import date

from app.agents import planner, watcher
from app.agents.doer import ics_for
from app.push import SendResult
from tests.test_planner import TODAY, FakeGateway, add_doc


def test_calendar_file_is_an_all_day_event_with_an_alert() -> None:
    ics = ics_for(
        {
            "id": "a1",
            "title": "Start visa renewal, at ICP",
            "payload": {
                "date": "2026-12-16",
                "why": "First; the ID goes with it",
                "official_channel": "ICP or GDRFA",
            },
        }
    )
    assert "DTSTART;VALUE=DATE:20261216" in ics
    assert "DTEND;VALUE=DATE:20261217" in ics
    assert "SUMMARY:Start visa renewal\\, at ICP" in ics  # commas escaped
    assert "First\\; the ID goes with it" in ics
    assert "TRIGGER:-PT15H" in ics
    assert ics.count("\r\n") > 10  # CRLF line endings


def make_plan(user) -> dict[str, dict]:
    add_doc(user, "residence_visa", date(2027, 1, 15))
    add_doc(user, "emirates_id", date(2027, 1, 20))
    add_doc(user, "passport", date(2030, 5, 1))
    add_doc(user, "health_insurance", date(2027, 6, 30))
    planner.plan_for_user(user.id, TODAY, gateway=FakeGateway())
    actions = user.get("/plan").json()["actions"]
    first = [a for a in actions if a["payload"]["doc_type"] == "residence_visa"]
    return {a["kind"]: a for a in first}


def test_only_approved_actions_can_be_done(new_user) -> None:
    user, other = new_user(), new_user()
    act = make_plan(user)["calendar_event"]

    r = user.post(f"/actions/{act['id']}/done")
    assert r.status_code == 409 and r.json()["detail"]["message"] == "Approve this action first."
    assert other.post(f"/actions/{act['id']}/done").status_code == 404

    user.post(f"/actions/{act['id']}/approve")
    done = user.post(f"/actions/{act['id']}/done")
    assert done.status_code == 200 and done.json()["status"] == "done"
    assert user.post(f"/actions/{act['id']}/done").json()["status"] == "done"  # idempotent


def test_checklist_saves_ticks_and_is_done_when_all_are(new_user) -> None:
    user = new_user()
    checklist = make_plan(user)["checklist"]
    assert (
        user.put(f"/actions/{checklist['id']}/checklist", json={"checked": [0]}).status_code == 409
    )

    user.post(f"/actions/{checklist['id']}/approve")
    part = user.put(f"/actions/{checklist['id']}/checklist", json={"checked": [0, 9]}).json()
    assert part["status"] == "approved" and part["payload"]["checked"] == [0]  # 9 ignored
    full = user.put(f"/actions/{checklist['id']}/checklist", json={"checked": [0, 1]}).json()
    assert full["status"] == "done"


def test_calendar_file_needs_approval(new_user) -> None:
    user = new_user()
    act = make_plan(user)["calendar_event"]
    assert user.get(f"/actions/{act['id']}/calendar.ics").status_code == 409
    user.post(f"/actions/{act['id']}/approve")
    r = user.get(f"/actions/{act['id']}/calendar.ics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/calendar")
    assert "BEGIN:VEVENT" in r.text


class FakeFcm:
    def __init__(self):
        self.sent = []

    def send(self, token, message):
        self.sent.append(message)
        return SendResult.SENT


def test_watcher_delivers_approved_reminders_on_their_day(new_user) -> None:
    user = new_user()
    user.put("/devices", json={"token": "fcm-" + "r" * 60, "platform": "android"})
    reminder = make_plan(user)["reminder"]
    day = date.fromisoformat(reminder["payload"]["date"])

    fcm = FakeFcm()
    early = watcher.run_once(TODAY, fcm=fcm, user_ids=[user.id], plan=False)
    assert early.reminders_sent == 0  # not approved yet

    user.post(f"/actions/{reminder['id']}/approve")
    on_day = watcher.run_once(day, fcm=fcm, user_ids=[user.id], plan=False)
    assert on_day.reminders_sent == 1
    assert any(m.title == "Reminder" and m.body == reminder["title"] for m in fcm.sent)
    status = next(a for a in user.get("/plan").json()["actions"] if a["id"] == reminder["id"])
    assert status["status"] == "done"
    again = watcher.run_once(day, fcm=fcm, user_ids=[user.id], plan=False)
    assert again.reminders_sent == 0
