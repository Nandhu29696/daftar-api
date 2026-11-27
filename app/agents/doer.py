"""Doer agent (D-036): carries out approved actions. Never sends, submits, pays or signs.

What "doing" means per kind:
- calendar_event: the app opens the phone's own calendar, pre-filled; the user saves it there.
  The web build downloads an .ics file instead (`ics_for`).
- reminder: the Watcher sends a push on the action's date (`due_reminders`), then marks it done.
- checklist: the user ticks items in the app; done when every item is ticked.
- draft_message: the user copies or shares the draft and sends it themselves; "Mark as sent".

Only approved actions can be done. Marking done runs as the service role (`agent:doer`):
row-level security lets users approve or reject, never mark done (migration 0002).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from app.db import as_service


def mark_done(action_id: str) -> dict | None:
    """Approved → done. Returns the row, or None if it isn't approved (anymore)."""
    with as_service("agent:doer") as conn:
        return conn.execute(
            """update public.actions set status = 'done', executed_at = now()
               where id = %s and status = 'approved'
               returning id""",
            [action_id],
        ).fetchone()


def due_reminders(today: date, user_ids: list[str] | None = None) -> list[dict]:
    """Approved reminders whose date has come, with their owner, oldest first."""
    scope = "and pl.user_id = any(%(users)s)" if user_ids is not None else ""
    with as_service("agent:doer") as conn:
        return conn.execute(
            f"""select a.id::text as id, a.title, pl.user_id::text as user_id
                from public.actions a join public.plans pl on pl.id = a.plan_id
                where a.kind = 'reminder' and a.status = 'approved'
                  and pl.status in ('proposed', 'approved')
                  and (a.payload ->> 'date')::date <= %(today)s {scope}
                order by (a.payload ->> 'date')""",  # noqa: S608
            {"today": today, "users": user_ids},
        ).fetchall()


def _ics_text(value: str) -> str:
    """RFC 5545 text escaping."""
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_for(action: dict) -> str:
    """An all-day event on the action's date, with an alert at 09:00 (phone time) the day before."""
    p = action["payload"]
    day = date.fromisoformat(p["date"])
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [p.get("why") or ""]
    if p.get("official_channel"):
        lines.append(f"You apply through {p['official_channel']}.")
    lines.append("Planned with Daftar. Daftar never submits, pays or signs anything.")
    description = _ics_text("\n".join(x for x in lines if x))
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Daftar//Renewal plan//EN",
            "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH",
            "BEGIN:VEVENT",
            f"UID:{action['id']}@daftar",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{day:%Y%m%d}",
            f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}",
            f"SUMMARY:{_ics_text(action['title'])}",
            f"DESCRIPTION:{description}",
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{_ics_text(action['title'])}",
            "TRIGGER:-PT15H",  # 09:00 the day before an all-day event
            "END:VALARM",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
