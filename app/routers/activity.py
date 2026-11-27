"""E-011: GET /activity, what Daftar and you did, newest first (from the audit log)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app import activity
from app.auth import User
from app.db import as_user

router = APIRouter(tags=["activity"])

AUDIT_ROWS = 600  # enough for weeks of normal use; a plan of 20 steps is 20 rows
RUN_ROWS = 100


class ActivityEvent(BaseModel):
    at: datetime
    who: Literal["you", "daftar", "system"]
    kind: str
    text: str
    count: int


@router.get("/activity", response_model=list[ActivityEvent])
def list_activity(user: User, limit: int = Query(50, ge=1, le=200)) -> list[dict]:
    """Plain-language events from the audit log and agent runs. No document contents."""
    with as_user(user) as conn:
        audit = conn.execute(
            """select actor, action, target_table, target_id, details, created_at
               from public.audit_log order by created_at desc limit %s""",
            [AUDIT_ROWS],
        ).fetchall()
        runs = conn.execute(
            """select agent::text as agent, outcome::text as outcome, latency_ms, created_at
               from public.agent_runs order by created_at desc limit %s""",
            [RUN_ROWS],
        ).fetchall()
        ids = {r["target_id"] for r in audit if r["target_id"]}
        docs = {
            r["id"]: r
            for r in conn.execute(
                """select d.id, d.type::text as type, d.status::text as status,
                          p.name as person, p.relation = 'self' as is_self
                   from public.documents d join public.people p on p.id = d.person_id
                   where d.id = any(%s)""",
                [list(ids)],
            ).fetchall()
        }
        people = {
            r["id"]: r
            for r in conn.execute(
                "select id, name, relation from public.people where id = any(%s)", [list(ids)]
            ).fetchall()
        }
        actions = {
            r["id"]: r
            for r in conn.execute(
                "select id, title from public.actions where id = any(%s)", [list(ids)]
            ).fetchall()
        }
    events = [e for r in audit if (e := activity.from_audit(r, docs, actions, people))]
    events += [e for r in runs if (e := activity.from_run(r))]
    return [
        {"at": e.at, "who": e.who, "kind": e.kind, "text": e.text, "count": e.count}
        for e in activity.collapse(events)[:limit]
    ]
