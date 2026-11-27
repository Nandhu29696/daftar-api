"""Watcher agent (D-050): deadline sync, reminder milestones, lock-screen-safe wording."""

from __future__ import annotations

from datetime import date, timedelta

import psycopg

from app.agents import watcher
from app.agents.watcher import Due, message_for, milestones, reminder_due, status_for
from app.push import SendResult

DUE = date(2027, 1, 15)
WINDOW = DUE - timedelta(30)


def due(**kw) -> Due:
    base = {
        "user_id": "u",
        "deadline_id": "d",
        "doc_type": "residence_visa",
        "is_self": True,
        "due_date": DUE,
        "window_start": WINDOW,
        "notified_on": None,
    }
    return Due(**{**base, **kw})


# --- Rules without a database --------------------------------------------------------------


def test_status_follows_the_window() -> None:
    assert status_for(WINDOW - timedelta(1), WINDOW, DUE) == "upcoming"
    assert status_for(WINDOW, WINDOW, DUE) == "in_window"
    assert status_for(DUE, WINDOW, DUE) == "in_window"
    assert status_for(DUE + timedelta(1), WINDOW, DUE) == "overdue"


def test_milestones_start_with_the_window() -> None:
    assert milestones(WINDOW, DUE) == [
        WINDOW,  # = due - 30
        DUE - timedelta(7),
        DUE - timedelta(1),
        DUE,
        DUE + timedelta(1),
    ]


def test_one_reminder_per_milestone() -> None:
    assert reminder_due(due(), WINDOW)
    assert not reminder_due(due(notified_on=WINDOW), WINDOW + timedelta(3))
    assert reminder_due(due(notified_on=WINDOW), DUE - timedelta(7))
    # Missed days (server down) still catch up once.
    assert reminder_due(due(notified_on=WINDOW), DUE - timedelta(2))


def test_lock_screen_text_has_no_names_or_numbers() -> None:
    mine = message_for([due()], DUE - timedelta(7))
    assert mine.body.startswith("Your residence visa expires on 15 Jan.")
    family = message_for([due(is_self=False, doc_type="health_insurance")], DUE)
    assert family.body.startswith("A family member's health insurance expires today.")
    late = message_for([due()], DUE + timedelta(3))
    assert late.title == "Renewal overdue"
    several = message_for([due(), due(due_date=DUE - timedelta(10))], DUE - timedelta(5))
    assert several.body.startswith("2 renewals need attention, 1 already overdue.")


# --- A run against the database -------------------------------------------------------------


class FakeFcm:
    def __init__(self):
        self.sent = []

    def send(self, token, message):
        self.sent.append((token, message))
        return SendResult.SENT


def add_document(user, doc_type: str, expiry: date) -> str:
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
    assert r.json()["status"] == "confirmed"
    return r.json()["id"]


def deadlines(db_url, document_id):
    with psycopg.connect(db_url) as conn:
        return conn.execute(
            "select due_date, window_start, status::text, notified_at is not null "
            "from public.deadlines where document_id = %s",
            [document_id],
        ).fetchall()


def test_run_syncs_deadlines_and_reminds_once_per_milestone(new_user, db_url) -> None:
    user = new_user()
    user.put("/devices", json={"token": "fcm-" + "w" * 60, "platform": "android"})
    visa = add_document(user, "residence_visa", DUE)  # rule: 30-day window
    passport = add_document(user, "passport", date(2030, 5, 1))  # far off
    fcm = FakeFcm()

    before = watcher.run_once(WINDOW - timedelta(1), fcm=fcm, user_ids=[user.id], plan=False)
    assert before.users_notified == 0
    assert deadlines(db_url, visa) == [(DUE, WINDOW, "upcoming", False)]
    assert deadlines(db_url, passport)[0][2] == "upcoming"

    opens = watcher.run_once(WINDOW, fcm=fcm, user_ids=[user.id], plan=False)
    assert opens.users_notified == 1
    assert opens.needs_plan == [user.id]
    assert deadlines(db_url, visa) == [(DUE, WINDOW, "in_window", True)]
    assert fcm.sent[-1][1].body.startswith("Your residence visa expires on 15 Jan.")

    again = watcher.run_once(WINDOW + timedelta(1), fcm=fcm, user_ids=[user.id], plan=False)
    assert again.users_notified == 0  # same milestone: quiet
    week = watcher.run_once(DUE - timedelta(7), fcm=fcm, user_ids=[user.id], plan=False)
    assert week.users_notified == 1
    assert len(fcm.sent) == 2


def test_new_expiry_replaces_the_deadline_and_done_stays_done(new_user, db_url) -> None:
    user = new_user()
    visa = add_document(user, "residence_visa", DUE)
    watcher.run_once(WINDOW, fcm=FakeFcm(), user_ids=[user.id], plan=False)

    renewed = DUE + timedelta(730)
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("update public.documents set expiry_date = %s where id = %s", [renewed, visa])
    watcher.run_once(WINDOW, fcm=FakeFcm(), user_ids=[user.id], plan=False)
    assert [r[0] for r in deadlines(db_url, visa)] == [renewed]

    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("update public.deadlines set status = 'done' where document_id = %s", [visa])
    watcher.run_once(renewed, fcm=FakeFcm(), user_ids=[user.id], plan=False)
    assert deadlines(db_url, visa)[0][2] == "done"


def test_without_push_deadlines_still_update(new_user, db_url, monkeypatch) -> None:
    from app.push import PushNotConfigured

    def not_configured():
        raise PushNotConfigured("none")

    monkeypatch.setattr(watcher, "get_fcm", not_configured)
    user = new_user()
    visa = add_document(user, "residence_visa", DUE)
    r = watcher.run_once(WINDOW, user_ids=[user.id], plan=False)
    assert r.push_skipped
    assert deadlines(db_url, visa) == [(DUE, WINDOW, "in_window", False)]
