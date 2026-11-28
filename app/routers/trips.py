"""E-014: POST /trip-check, before travel."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, model_validator

from app import trips
from app.agents.watcher import today_in_dubai
from app.auth import User
from app.db import as_user

router = APIRouter(tags=["trips"])


class TripCheck(BaseModel):
    depart: date
    back: date
    people: list[UUID] = []  # empty: everyone in the family

    @model_validator(mode="after")
    def _order(self) -> TripCheck:
        if self.back < self.depart:
            raise ValueError("The return date must be after the departure date.")
        return self


@router.post("/trip-check")
def trip_check(body: TripCheck, user: User) -> dict[str, Any]:
    """Checked in code from the user's own confirmed documents. Nothing is saved."""
    with as_user(user) as conn:
        rows = conn.execute("select id, name from public.people").fetchall()
        people = {str(r["id"]): r["name"] for r in rows}
        if body.people:
            wanted = {str(p) for p in body.people}
            if not wanted <= set(people):
                raise HTTPException(404, {"code": "not_found", "message": "Unknown person."})
            people = {k: v for k, v in people.items() if k in wanted}
        docs = conn.execute(
            """select person_id::text, type::text as type, expiry_date
                 from public.documents where status = 'confirmed'"""
        ).fetchall()
    found = trips.check(people, docs, body.depart, body.back, today_in_dubai())
    return {
        "days": (body.back - body.depart).days,
        "verdict": found[0].level if found else "ok",
        "findings": [asdict(f) for f in found],
    }
