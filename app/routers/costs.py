"""E-015: GET /costs, official fees for renewals due soon."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app import costs
from app.agents.watcher import today_in_dubai
from app.auth import User
from app.config import settings
from app.db import as_user

router = APIRouter(tags=["costs"])


@router.get("/costs")
def renewal_costs(user: User, days: int = Query(90, ge=1, le=365)) -> dict[str, Any]:
    """Official fees for what expires in the next `days` days. Unknown fees are flagged
    [To validate], never guessed."""
    with as_user(user) as conn:
        people = {
            str(r["id"]): r["name"] for r in conn.execute("select id, name from public.people")
        }
        docs = conn.execute(
            """select person_id::text, type::text as type, issue_date, expiry_date
                 from public.documents where status = 'confirmed' and expiry_date is not null"""
        ).fetchall()
    return costs.estimate(docs, people, today_in_dubai(), days, settings.default_emirate)
