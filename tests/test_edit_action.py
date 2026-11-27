"""Editing an action before approval (D-041), and edits surviving a replan."""

from __future__ import annotations

import psycopg

from app.agents import planner
from tests.test_doer import make_plan
from tests.test_planner import TODAY, FakeGateway


def test_edit_calendar_title_and_date(new_user) -> None:
    user = new_user()
    cal = make_plan(user)["calendar_event"]  # residence visa, expires 2027-01-15
    r = user.patch(
        f"/actions/{cal['id']}", json={"title": "Visa renewal at ICP", "date": "2027-01-05"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["title"] == "Visa renewal at ICP"
    assert body["payload"]["date"] == "2027-01-05"
    assert body["payload"]["edited"] is True
    assert body["status"] == "proposed"  # still needs approval


def test_dates_must_be_between_today_and_expiry(new_user) -> None:
    user = new_user()
    cal = make_plan(user)["calendar_event"]
    for bad in ("2025-01-01", "2027-02-01"):
        r = user.patch(f"/actions/{cal['id']}", json={"date": bad})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "date_out_of_range"


def test_each_kind_changes_only_its_own_fields(new_user) -> None:
    user = new_user()
    acts = make_plan(user)
    r = user.patch(f"/actions/{acts['calendar_event']['id']}", json={"body": "hi"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "not_editable"

    draft = user.patch(
        f"/actions/{acts['draft_message']['id']}",
        json={"subject": "Visa renewal", "body": "Hello HR, please start my renewal."},
    ).json()
    assert draft["payload"]["body"] == "Hello HR, please start my renewal."

    items = user.patch(
        f"/actions/{acts['checklist']['id']}", json={"items": ["Passport", "  ", "Photo"]}
    ).json()
    assert items["payload"]["items"] == ["Passport", "Photo"]
    empty = user.patch(f"/actions/{acts['checklist']['id']}", json={"items": [" "]})
    assert empty.status_code == 422


def test_decided_actions_cannot_be_edited(new_user) -> None:
    user, other = new_user(), new_user()
    cal = make_plan(user)["calendar_event"]
    assert other.patch(f"/actions/{cal['id']}", json={"title": "x"}).status_code == 404
    user.post(f"/actions/{cal['id']}/approve")
    r = user.patch(f"/actions/{cal['id']}", json={"title": "x"})
    assert r.status_code == 409


def test_edits_and_finished_actions_survive_a_replan(new_user, db_url) -> None:
    user = new_user()
    acts = make_plan(user)
    cal, draft = acts["calendar_event"], acts["draft_message"]
    user.patch(f"/actions/{cal['id']}", json={"title": "Visa at ICP", "date": "2027-01-06"})
    user.post(f"/actions/{draft['id']}/approve")
    user.post(f"/actions/{draft['id']}/done")

    with psycopg.connect(db_url, autocommit=True) as conn:  # the Emirates ID date changes
        conn.execute(
            """update public.documents set expiry_date = '2027-01-23'
               where type = 'emirates_id' and person_id in
                 (select id from public.people where owner_user_id = %s)""",
            [user.id],
        )
    assert planner.plan_for_user(user.id, TODAY, gateway=FakeGateway()).changed

    actions = user.get("/plan").json()["actions"]
    visa = {a["kind"]: a for a in actions if a["payload"]["doc_type"] == "residence_visa"}
    assert visa["calendar_event"]["title"] == "Visa at ICP"
    assert visa["calendar_event"]["payload"]["date"] == "2027-01-06"
    assert visa["draft_message"]["status"] == "done"  # not asked again
