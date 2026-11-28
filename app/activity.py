"""E-011: what Daftar did and when, in plain words, from the audit log and agent runs.

The audit log never holds document contents (the triggers copy only which columns changed), and
this adds nothing from documents beyond their type and whose they are. Each row becomes one
event; bursts (a plan of 17 steps, a sample-data reset) collapse into one line.

Who did it matters most here, so every event says it: "You approved ...", "Daftar proposed ...".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

Who = Literal["you", "daftar", "system"]

DOC_LABELS = {
    "emirates_id": "Emirates ID",
    "residence_visa": "residence visa",
    "tenancy_contract": "tenancy contract",
    "health_insurance": "health insurance",
    "passport": "passport",
    "vehicle_registration": "vehicle registration",
    "driving_licence": "driving licence",
    "other": "document",
}
BURST = timedelta(minutes=2)


@dataclass
class Event:
    at: datetime
    who: Who
    kind: str  # added_document, confirmed_date, proposed_steps, approved, ... (for icons)
    text: str
    count: int = 1
    key: tuple = field(default=(), repr=False)  # rows with the same key in a burst collapse


def _who(actor: str) -> Who:
    if actor == "user":
        return "you"
    if actor.startswith("agent:"):
        return "daftar"
    return "system"


def _doc(target: dict | None) -> str:
    if not target:
        return "a document"
    label = DOC_LABELS.get(target.get("type") or "", "document")
    person = (target.get("person") or "").split(" ")[0]
    return f"{person}'s {label}" if person and not target.get("is_self") else f"your {label}"


def from_audit(row: dict, docs: dict, actions: dict, people: dict | None = None) -> Event | None:
    """One audit row as an event, or None for bookkeeping nobody needs to see."""
    who, table, action = _who(row["actor"]), row["target_table"], row["action"]
    details: dict[str, Any] = row.get("details") or {}
    changed = set(details.get("changed_columns") or [])
    at, target_id = row["created_at"], row.get("target_id")
    if who == "system":
        # Sample data reset (judge account, tester): many rows, one line.
        if row["actor"].startswith("system:judge_reset") or row["actor"].startswith(
            "system:test_data"
        ):
            return Event(at, "system", "reset", "Sample data was reset", key=("reset",))
        return None

    if table == "documents":
        doc = docs.get(target_id)
        if action == "insert":
            return Event(at, who, "added_document", f"You added {_doc(doc)}")
        if action == "delete":
            return Event(at, who, "removed_document", "A document was removed")
        if "expiry_date" in changed or "issue_date" in changed:
            return Event(at, who, "confirmed_date", f"You confirmed the dates on {_doc(doc)}")
        if "status" in changed and doc:
            status = doc.get("status")
            if status == "conflict":
                return Event(
                    at, who, "conflict", f"Flagged two copies of {_doc(doc)} that disagree"
                )
            if status == "archived":
                return Event(at, who, "archived", f"Archived an older copy of {_doc(doc)}")
            if status == "confirmed":
                return Event(at, who, "kept", f"You kept the right copy of {_doc(doc)}")
        return None

    if table == "plans" and action == "insert":
        return Event(at, who, "planned", "Daftar updated your renewal plan", key=("planned",))

    if table == "actions":
        title = (actions.get(target_id) or {}).get("title")
        step = f": {title}" if title else " a step"  # the step may be gone since (a replan)
        if action == "insert" and who == "daftar":
            return Event(
                at, who, "proposed", "Daftar proposed {n} for your approval", key=("proposed",)
            )
        to = details.get("status_to")
        if to == "approved" and who == "daftar":
            # E-020: a kind the user lets go ahead without asking.
            return Event(at, who, "approved", f"Daftar approved{step} (allowed in your settings)")
        if to == "approved":
            return Event(at, who, "approved", f"You approved{step}")
        if to == "rejected":
            return Event(at, who, "rejected", f"You rejected{step}")
        if to == "done":
            text = f"Daftar completed{step}" if who == "daftar" else f"You marked done{step}"
            return Event(at, who, "done", text)
        if "payload" in changed and who == "you":
            return Event(at, who, "edited", f"You edited{step}")
        return None

    if table == "trip_plans":
        to = details.get("status_to")
        if action == "insert":
            return Event(at, "daftar", "proposed", "Daftar drafted a trip plan for your approval")
        if to == "approved":
            return Event(at, who, "approved", "You approved a trip plan")
        if "revision" in changed:
            return Event(at, who, "edited", "You asked for changes to a trip plan")
        if action == "delete":
            return Event(at, who, "removed_document", "A trip plan was removed")
        return None

    if table == "people" and action == "insert" and who == "you":
        person = (people or {}).get(target_id)
        if person is None or person.get("relation") == "self":
            return None  # your own profile, made at sign-up (or since removed)
        first = (person.get("name") or "").split(" ")[0]
        return Event(at, who, "added_person", f"You added {first} to your family")

    if table == "users" and action == "update":
        if changed & {"consent_server_processing", "consent_family_data"}:
            return Event(at, who, "privacy", "You changed your privacy permissions")
    return None


def from_run(row: dict) -> Event | None:
    """Daftar's own model calls: metrics only (no contents were ever stored)."""
    at, agent, outcome = row["created_at"], row["agent"], row["outcome"]
    seconds = f" in {row['latency_ms'] / 1000:.0f} s" if row.get("latency_ms") else ""
    if agent == "reader":
        if outcome == "error":
            return Event(at, "daftar", "read_failed", "Daftar couldn't read a photo")
        if outcome == "asked_user":
            return Event(
                at, "daftar", "read", f"Daftar read a photo{seconds} and asked you to check"
            )
        return Event(at, "daftar", "read", f"Daftar read a photo{seconds}")
    if agent == "assistant":
        if outcome == "declined":
            return Event(at, "daftar", "declined", "Daftar declined a request outside what it does")
        if outcome == "error":
            return None
        return Event(at, "daftar", "answered", "Daftar answered a question")
    return None  # planner wording and watcher runs show up through the plan and reminders


def collapse(events: list[Event]) -> list[Event]:
    """Newest first; a run of events with the same key within a few minutes becomes one."""
    out: list[Event] = []
    for e in sorted(events, key=lambda e: e.at, reverse=True):
        last = out[-1] if out else None
        if e.key and last and last.key == e.key and last.at - e.at <= BURST:
            last.count += 1
            continue
        out.append(e)
    for e in out:
        if "{n}" in e.text:
            e.text = e.text.replace("{n}", f"{e.count} step" + ("s" if e.count != 1 else ""))
    return out
