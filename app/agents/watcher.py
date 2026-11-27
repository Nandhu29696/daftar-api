"""Watcher agent (D-050): the daily deadline check.

Once a day it
1. keeps `deadlines` in step with confirmed documents: due date = expiry date, window start =
   due date minus the rule's renewal window (60 days for types without a rule). Status is
   upcoming / in_window / overdue; rows the user marked done or dismissed are left alone;
2. sends one push reminder per user when a milestone is reached: the window opens, 30, 7 and
   1 day(s) before, the expiry day, and the day after. Several documents make one message.
   Lock-screen text names the document type only, never a person's name or a number;
3. asks the Planner (D-035) to plan for users with something in window, then reminds them.

No model is called. It runs as the service role and writes `agent:watcher` to the audit log.

    python -m app.agents.watcher                 # one run now (cron, or by hand)
    python -m app.agents.watcher --daily 06:00   # stays up and runs every day (Dubai time)
"""

from __future__ import annotations

import argparse
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import settings
from app.db import as_service
from app.push import FcmClient, Message, PushNotConfigured, get_fcm, notify_user

log = logging.getLogger("daftar.watcher")

DUBAI = ZoneInfo("Asia/Dubai")
DEFAULT_WINDOW_DAYS = 60
ACTIVE = ("upcoming", "in_window", "overdue")

LABELS = {
    "emirates_id": "Emirates ID",
    "residence_visa": "residence visa",
    "tenancy_contract": "tenancy contract",
    "health_insurance": "health insurance",
    "passport": "passport",
    "vehicle_registration": "vehicle registration",
    "driving_licence": "driving licence",
    "other": "document",
}


@dataclass
class Due:
    user_id: str
    deadline_id: str
    doc_type: str
    is_self: bool
    due_date: date
    window_start: date
    notified_on: date | None


@dataclass
class RunResult:
    deadlines_synced: int = 0
    users_notified: int = 0
    messages: dict[str, Message] = field(default_factory=dict)  # user_id -> what was sent
    needs_plan: list[str] = field(default_factory=list)  # for the Planner (D-035)
    push_skipped: bool = False
    reminders_sent: int = 0  # approved reminder actions delivered (D-036)


def today_in_dubai() -> date:
    return datetime.now(DUBAI).date()


def status_for(today: date, window_start: date, due: date) -> str:
    if today > due:
        return "overdue"
    if today >= window_start:
        return "in_window"
    return "upcoming"


def milestones(window_start: date, due: date) -> list[date]:
    days = [window_start, due - timedelta(30), due - timedelta(7), due - timedelta(1), due]
    days.append(due + timedelta(1))
    return sorted({d for d in days if d >= window_start})


def reminder_due(d: Due, today: date) -> bool:
    """A milestone has been reached since the last reminder for this deadline."""
    last = d.notified_on or date.min
    return any(last < m <= today for m in milestones(d.window_start, d.due_date))


def _when(due: date, today: date) -> str:
    days = (due - today).days
    if days < 0:
        return f"expired on {due.day} {due:%b}"
    if days == 0:
        return "expires today"
    if days == 1:
        return "expires tomorrow"
    return f"expires on {due.day} {due:%b}"


def message_for(items: list[Due], today: date) -> Message:
    """Lock-screen safe: document type and date only, never names or numbers."""
    if len(items) == 1:
        d = items[0]
        whose = "Your" if d.is_self else "A family member's"
        return Message(
            title="Renewal coming up" if d.due_date >= today else "Renewal overdue",
            body=f"{whose} {LABELS.get(d.doc_type, 'document')} {_when(d.due_date, today)}. "
            "Open Daftar to see what to do first.",
            data={"screen": "plan"},
        )
    overdue = sum(1 for d in items if d.due_date < today)
    lead = f"{len(items)} renewals need attention"
    if overdue:
        lead += f", {overdue} already overdue"
    return Message(
        title="Renewals coming up",
        body=f"{lead}. Open Daftar to see the order to do them in.",
        data={"screen": "plan"},
    )


def sync_deadlines(conn, today: date, user_ids: list[str] | None) -> int:
    """Creates or updates one deadline per confirmed document; drops stale ones."""
    scope = "and p.owner_user_id = any(%(users)s)" if user_ids is not None else ""
    params = {"today": today, "users": user_ids, "default": DEFAULT_WINDOW_DAYS}
    # Expiry changed or document no longer confirmed: the old active deadline goes.
    conn.execute(
        f"""delete from public.deadlines dl
            using public.documents d, public.people p
            where dl.document_id = d.id and d.person_id = p.id {scope}
              and dl.status in ('upcoming', 'in_window', 'overdue')
              and (d.status <> 'confirmed' or d.expiry_date is distinct from dl.due_date)""",  # noqa: S608
        params,
    )
    rows = conn.execute(
        f"""with rule as (
              select distinct on (doc_type) doc_type, renew_window_days
              from public.rules order by doc_type, (emirate = 'ALL') desc, renew_window_days desc
            ), wanted as (
              select d.id as document_id, d.expiry_date as due_date,
                     d.expiry_date - coalesce(r.renew_window_days, %(default)s) as window_start
              from public.documents d
              join public.people p on p.id = d.person_id
              left join rule r on r.doc_type = d.type
              where d.status = 'confirmed' and d.expiry_date is not null {scope}
            )
            insert into public.deadlines (document_id, due_date, window_start, status,
                                          last_checked_at)
            select document_id, due_date, window_start,
                   (case when %(today)s > due_date then 'overdue'
                         when %(today)s >= window_start then 'in_window'
                         else 'upcoming' end)::public.deadline_status,
                   now()
            from wanted
            on conflict (document_id, due_date) do update
              set window_start = excluded.window_start,
                  status = case when public.deadlines.status in ('done', 'dismissed')
                                then public.deadlines.status else excluded.status end,
                  last_checked_at = now()
            returning id""",  # noqa: S608
        params,
    ).fetchall()
    return len(rows)


def _active_deadlines(conn, user_ids: list[str] | None) -> list[Due]:
    scope = "and p.owner_user_id = any(%(users)s)" if user_ids is not None else ""
    rows = conn.execute(
        f"""select p.owner_user_id as user_id, dl.id as deadline_id, d.type as doc_type,
                   p.relation = 'self' as is_self, dl.due_date, dl.window_start,
                   (dl.notified_at at time zone 'Asia/Dubai')::date as notified_on
            from public.deadlines dl
            join public.documents d on d.id = dl.document_id
            join public.people p on p.id = d.person_id
            where dl.status in ('in_window', 'overdue') {scope}
            order by dl.due_date""",  # noqa: S608
        {"users": user_ids},
    ).fetchall()
    return [
        Due(**{**r, "user_id": str(r["user_id"]), "deadline_id": str(r["deadline_id"])})
        for r in rows
    ]


def run_once(
    today: date | None = None,
    *,
    fcm: FcmClient | None = None,
    user_ids: list[str] | None = None,
    plan: bool = True,
    gateway=None,
) -> RunResult:
    """One daily check. `user_ids` limits it to some accounts (tests share a database)."""
    today = today or today_in_dubai()
    result = RunResult()
    with as_service("agent:watcher") as conn:
        result.deadlines_synced = sync_deadlines(conn, today, user_ids)
        active = _active_deadlines(conn, user_ids)

    by_user: dict[str, list[Due]] = defaultdict(list)
    for d in active:
        by_user[d.user_id].append(d)
    result.needs_plan = sorted(by_user)

    # Plan first, so a reminder opens onto a ready plan (D-035). Only users whose plan
    # changed reach the model; a failure for one user doesn't stop the rest.
    if plan:
        from app.agents.planner import plan_for_user

        for user_id in result.needs_plan:
            try:
                plan_for_user(user_id, today, gateway=gateway)
            except Exception:
                log.exception("planning failed for one user")

    if fcm is None:
        try:
            fcm = get_fcm()
        except PushNotConfigured:
            log.warning("Push not configured: deadlines updated, no reminders sent")
            result.push_skipped = True
            return result

    # Approved reminders whose day has come (D-036): send, then the Doer marks them done.
    from app.agents.doer import due_reminders, mark_done

    for r in due_reminders(today, user_ids):
        counts = notify_user(
            r["user_id"],
            Message(title="Reminder", body=r["title"], data={"screen": "plan"}),
            fcm,
        )
        if not counts["failed"]:
            mark_done(r["id"])
            result.reminders_sent += 1

    for user_id, items in by_user.items():
        if not any(reminder_due(d, today) for d in items):
            continue
        message = message_for(items, today)
        counts = notify_user(user_id, message, fcm)
        if counts["failed"]:
            continue  # try again on the next run
        result.users_notified += 1
        result.messages[user_id] = message
        with as_service("agent:watcher") as conn:
            conn.execute(
                # Stamped with the run's own date (noon in Dubai), so a catch-up or test run
                # for another day judges later milestones correctly. Same as now() normally.
                """update public.deadlines
                   set notified_at = (%s::date + time '12:00') at time zone 'Asia/Dubai'
                   where id = any(%s)""",
                [today, [d.deadline_id for d in items]],
            )
            conn.execute(
                """insert into public.agent_runs (user_id, agent, outcome)
                   values (%s, 'watcher', 'ok')""",
                [user_id],
            )
    return result


def _seconds_until(hhmm: str) -> float:
    hour, minute = (int(x) for x in hhmm.split(":"))
    now = datetime.now(DUBAI)
    nxt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return (nxt - now).total_seconds()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--daily", metavar="HH:MM", help="run every day at this Dubai time")
    args = parser.parse_args()
    while True:
        if args.daily:
            time.sleep(_seconds_until(args.daily))
        try:
            if settings.judge_email and settings.judge_password:
                from app.judge import reset_judge

                try:
                    reset_judge()  # each day starts with clean sample data (D-049)
                except Exception:
                    log.exception("judge reset failed")
            r = run_once()
            log.info(
                "deadlines=%d notified=%d needs_plan=%d push_skipped=%s",
                r.deadlines_synced,
                r.users_notified,
                len(r.needs_plan),
                r.push_skipped,
            )
        except Exception:  # keep the daily loop alive; the next run tries again
            log.exception("watcher run failed")
            if not args.daily:
                raise
        if not args.daily:
            return


if __name__ == "__main__":
    main()
