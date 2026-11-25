"""The current renewal plan and the user's decision on each proposed action."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException

from app.auth import User
from app.db import as_user
from app.models import Action, Plan

router = APIRouter(tags=["plan"])

_ACTION = "id, step_order, kind, title, payload, status, approved_at, rejected_at"


@router.get("/plan", response_model=Plan | None)
def current_plan(user: User) -> dict | None:
    with as_user(user) as conn:
        plan = conn.execute(
            """select id, status, summary, created_at from public.plans
               where status in ('proposed', 'approved') order by created_at desc limit 1"""
        ).fetchone()
        if not plan:
            return None
        plan["actions"] = conn.execute(
            f"select {_ACTION} from public.actions where plan_id = %s order by step_order",  # noqa: S608
            [plan["id"]],
        ).fetchall()
    return plan


def _decide(action_id: UUID, user: User, set_sql: str) -> dict:
    with as_user(user) as conn:
        row = conn.execute(
            f"""update public.actions set {set_sql}
                where id = %s and status = 'proposed'
                returning {_ACTION}""",  # noqa: S608
            [action_id],
        ).fetchone()
        if row:
            return row
        exists = conn.execute(
            "select status from public.actions where id = %s", [action_id]
        ).fetchone()
    if not exists:
        raise HTTPException(404, {"code": "not_found", "message": "That action doesn't exist."})
    raise HTTPException(
        409,
        {"code": "already_decided", "message": f"This action is already {exists['status']}."},
    )


@router.post("/actions/{action_id}/approve", response_model=Action)
def approve(action_id: UUID, user: User) -> dict:
    """Approval point: nothing runs until the user approves it (Agent Card)."""
    return _decide(action_id, user, "status = 'approved', approved_at = now()")


@router.post("/actions/{action_id}/reject", response_model=Action)
def reject(action_id: UUID, user: User) -> dict:
    return _decide(action_id, user, "status = 'rejected', rejected_at = now()")
