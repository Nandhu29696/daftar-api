"""Doing and editing actions (D-036, D-041). Approve and reject live in plans.py."""

from __future__ import annotations

import datetime as dt
import json
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from app.agents.doer import ics_for, mark_done
from app.agents.watcher import today_in_dubai
from app.auth import User
from app.db import as_user
from app.models import Action

router = APIRouter(tags=["plan"])

_ACTION = "id, step_order, kind, title, payload, status, approved_at, rejected_at"


def _own_action(user: User, action_id: UUID) -> dict:
    """The caller's action (RLS hides everyone else's), or 404."""
    with as_user(user) as conn:
        row = conn.execute(
            f"select {_ACTION} from public.actions where id = %s",  # noqa: S608
            [action_id],
        ).fetchone()
    if not row:
        raise HTTPException(404, {"code": "not_found", "message": "That action doesn't exist."})
    return row


def _needs_approval(row: dict) -> HTTPException:
    message = (
        "Approve this action first."
        if row["status"] == "proposed"
        else f"This action is {row['status']}, so it can't be done."
    )
    return HTTPException(409, {"code": "not_approved", "message": message})


@router.post("/actions/{action_id}/done", response_model=Action)
def action_done(action_id: UUID, user: User) -> dict:
    """The app did it (calendar saved, draft sent by the user). Approved actions only."""
    row = _own_action(user, action_id)
    if row["status"] == "done":
        return row
    if row["status"] != "approved":
        raise _needs_approval(row)
    mark_done(str(action_id))
    return _own_action(user, action_id)


class ActionEdit(BaseModel):
    """What the user may change before approving (D-041). Unset fields stay as they are."""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    date: dt.date | None = None
    subject: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=4000)
    items: list[str] | None = Field(default=None, max_length=20)


_EDITABLE = {
    "calendar_event": {"title", "date"},
    "reminder": {"title", "date"},
    "checklist": {"title", "items"},
    "draft_message": {"title", "subject", "body"},
}


@router.patch("/actions/{action_id}", response_model=Action)
def edit_action(action_id: UUID, body: ActionEdit, user: User) -> dict:
    """Changes a proposed action before the user approves it. Kinds limit what can change."""
    row = _own_action(user, action_id)
    if row["status"] != "proposed":
        raise HTTPException(
            409,
            {
                "code": "already_decided",
                "message": "Only an action you haven't decided can be edited.",
            },
        )
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    allowed = _EDITABLE.get(row["kind"], {"title"})
    if extra := sorted(set(changes) - allowed):
        raise HTTPException(
            422,
            {"code": "not_editable", "message": f"This action can't change: {', '.join(extra)}."},
        )
    payload = dict(row["payload"])
    if "date" in changes:
        today = today_in_dubai()
        due = dt.date.fromisoformat(payload["due_date"]) if payload.get("due_date") else None
        latest = max(due, today) if due else None
        if changes["date"] < today or (latest and changes["date"] > latest):
            raise HTTPException(
                422,
                {
                    "code": "date_out_of_range",
                    "message": "Pick a date from today up to the expiry date"
                    + (f" ({due.day} {due:%b %Y})." if due else "."),
                },
            )
        payload["date"] = changes["date"].isoformat()
    if "items" in changes:
        items = [i.strip()[:200] for i in changes["items"] if i.strip()]
        if not items:
            raise HTTPException(
                422, {"code": "empty_checklist", "message": "Keep at least one item."}
            )
        payload["items"] = items
        payload.pop("checked", None)
    for key in ("subject", "body"):
        if key in changes:
            payload[key] = changes[key].strip()
    payload["edited"] = True
    with as_user(user) as conn:
        conn.execute(
            """update public.actions set title = %s, payload = %s
               where id = %s and status = 'proposed'""",
            [
                changes.get("title", row["title"]).strip(),
                json.dumps(payload, ensure_ascii=False),
                action_id,
            ],
        )
    return _own_action(user, action_id)


class ChecklistIn(BaseModel):
    checked: list[int] = Field(default_factory=list, max_length=50)


@router.put("/actions/{action_id}/checklist", response_model=Action)
def save_checklist(action_id: UUID, body: ChecklistIn, user: User) -> dict:
    """Which items are ticked. When all are, the checklist is done."""
    row = _own_action(user, action_id)
    if row["kind"] != "checklist":
        raise HTTPException(422, {"code": "not_a_checklist", "message": "This isn't a checklist."})
    if row["status"] not in ("approved", "done"):
        raise _needs_approval(row)
    items = row["payload"].get("items") or []
    checked = sorted({i for i in body.checked if 0 <= i < len(items)})
    with as_user(user) as conn:
        conn.execute(
            """update public.actions
               set payload = payload || jsonb_build_object('checked', %s::jsonb)
               where id = %s and status = 'approved'""",
            [json.dumps(checked), action_id],
        )
    if items and len(checked) == len(items):
        mark_done(str(action_id))
    return _own_action(user, action_id)


@router.get("/actions/{action_id}/calendar.ics")
def calendar_file(action_id: UUID, user: User) -> Response:
    """For the web build: an .ics file to open in any calendar."""
    row = _own_action(user, action_id)
    if row["kind"] not in ("calendar_event", "reminder") or not row["payload"].get("date"):
        raise HTTPException(422, {"code": "no_date", "message": "This action has no date."})
    if row["status"] not in ("approved", "done"):
        raise _needs_approval(row)
    return Response(
        ics_for({**row, "id": str(row["id"])}),
        media_type="text/calendar",
        headers={"Content-Disposition": 'attachment; filename="daftar.ics"'},
    )
