"""E-023: trip plans. Plan, ask for changes, approve; nothing is booked.

POST /trip-plans                 destination + dates -> a draft plan
GET  /trip-plans                 the user's trips, soonest first (past trips dropped after 7 days)
GET  /trip-plans/{id}
POST /trip-plans/{id}/revise     {feedback} -> the plan rewritten, still a draft
POST /trip-plans/{id}/approve    the user accepts it (Home shows it as the next trip)
DELETE /trip-plans/{id}

The document check is code (app/trips.py), the forecast is Open-Meteo, and the model only words
the plan (app/agents/trip_planner.py). Without server-processing consent, or when the model is
down, the plan is written by code from the same facts.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, ValidationError, model_validator

from app import trips, weather
from app.agents import scope, trip_planner
from app.auth import User
from app.db import as_service, as_user
from app.errors import api_error
from app.gateway import GatewayError, GatewayResult, ModelGateway, get_gateway
from app.routers.documents import dubai_today

router = APIRouter(tags=["trip plans"])

MAX_TRIP_DAYS = 365


class Destination(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    region: str | None = Field(default=None, max_length=80)
    country: str | None = Field(default=None, max_length=80)
    country_code: str | None = Field(default=None, max_length=3)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class TripPlanCreate(BaseModel):
    destination: Destination
    depart: date
    back: date
    people: list[UUID] = []  # empty: everyone in the family
    purpose: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def _dates(self) -> TripPlanCreate:
        if self.back < self.depart:
            raise ValueError("The return date must be after the departure date.")
        if (self.back - self.depart).days > MAX_TRIP_DAYS:
            raise ValueError("Trips can be up to a year long.")
        return self


class Revise(BaseModel):
    feedback: str = Field(min_length=2, max_length=300)


def _not_found() -> HTTPException:
    return HTTPException(404, {"code": "not_found", "message": "Trip not found."})


def _out_of_scope(text: str | None, names: list[str]):
    """Payments, filings, forged papers, other people's data: declined like Ask (D-054)."""
    if not text:
        return None
    refused = scope.check(text, names)
    if refused:
        return api_error(422, "out_of_scope", refused.message)
    return None


def _relation(p: dict) -> str:
    return "you" if p["relation"] == "self" else (p["relation"] or "family member")


def _facts_from_db(user: User, wanted: list[str]) -> dict[str, Any]:
    with as_user(user) as conn:
        me = conn.execute(
            "select language, consent_server_processing as consent from public.users"
        ).fetchone()
        people = conn.execute(
            "select id::text as id, name, relation::text as relation from public.people"
        ).fetchall()
        docs = conn.execute(
            """select person_id::text, type::text as type, expiry_date
                 from public.documents where status = 'confirmed'"""
        ).fetchall()
    by_id = {p["id"]: p for p in people}
    if wanted:
        if not set(wanted) <= set(by_id):
            raise HTTPException(404, {"code": "not_found", "message": "Unknown person."})
        by_id = {k: v for k, v in by_id.items() if k in wanted}
    return {
        "language": (me or {}).get("language") or "en",
        "consent": bool((me or {}).get("consent")),
        "people": by_id,
        "docs": docs,
        "all_names": [p["name"] for p in people],
    }


def _check(db: dict[str, Any], depart: date, back: date, today: date) -> list[dict[str, Any]]:
    names = {pid: p["name"] for pid, p in db["people"].items()}
    relation_of = {p["name"]: _relation(p) for p in db["people"].values()}
    found = trips.check(names, db["docs"], depart, back, today)
    return [{**asdict(f), "who": relation_of.get(f.person, "everyone")} for f in found]


def _forecast(service: weather.WeatherService, dest: dict, depart: date, back: date, today: date):
    try:
        return service.daily_between(dest["latitude"], dest["longitude"], depart, back, today)
    except weather.WeatherError:
        return {"covered": False, "days": [], "from": None, "unavailable": True}


def _log_run(user: User, run: GatewayResult | None, outcome: str) -> None:
    with as_service("agent:trip_planner") as conn:
        conn.execute(
            """insert into public.agent_runs
                 (user_id, agent, model, tokens_in, tokens_out, cost_aed, latency_ms, outcome,
                  trace_id)
               values (%s, 'trip_planner', %s, %s, %s, %s, %s, %s, %s)""",
            [
                user.id,
                run.model if run else None,
                run.tokens_in if run else 0,
                run.tokens_out if run else 0,
                run.cost_aed if run else 0,
                run.latency_ms if run else None,
                outcome,
                run.trace_id if run else None,
            ],
        )


def _word(
    user: User,
    gateway: ModelGateway,
    db: dict[str, Any],
    facts: dict[str, Any],
    depart: date,
    back: date,
    verdict: str,
) -> trip_planner.Worded:
    if not db["consent"]:
        return trip_planner.fallback(facts, depart, back, verdict)
    try:
        worded = trip_planner.word(gateway, facts, depart, back)
    except (GatewayError, ValueError, ValidationError):
        _log_run(user, None, "error")
        return trip_planner.fallback(facts, depart, back, verdict)
    _log_run(user, worded.run, worded.run.outcome if worded.run else "ok")
    return worded


def _row_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "destination": row["destination"],
        "depart": row["depart"].isoformat(),
        "back": row["back"].isoformat(),
        "days": (row["back"] - row["depart"]).days,
        "people": [str(p) for p in row["people"] or []],
        "purpose": row["purpose"],
        "status": row["status"],
        "verdict": row["verdict"],
        "findings": [
            {k: f.get(k) for k in ("person", "level", "text", "source")} for f in row["findings"]
        ],
        "weather": row["weather"],
        "plan": row["plan"],
        "worded_by": row["worded_by"],
        "revision": row["revision"],
        "approved_at": row["approved_at"].isoformat() if row["approved_at"] else None,
    }


_COLUMNS = """id, destination, depart, back, people, purpose, status, verdict, findings, weather,
              plan, worded_by, revision, approved_at"""


def _compose(
    user: User,
    gateway: ModelGateway,
    service: weather.WeatherService,
    today: date,
    db: dict[str, Any],
    *,
    destination: dict[str, Any],
    depart: date,
    back: date,
    purpose: str | None,
    feedback: str | None = None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Document check (code) + forecast (Open-Meteo) + the worded plan: the row's new values."""
    findings = _check(db, depart, back, today)
    verdict = findings[0]["level"] if findings else "ok"
    forecast = _forecast(service, destination, depart, back, today)
    facts = trip_planner.facts_for(
        today=today,
        language=db["language"],
        destination=destination,
        depart=depart,
        back=back,
        travellers=sorted({_relation(p) for p in db["people"].values()}),
        purpose=purpose,
        feedback=feedback,
        findings=findings,
        forecast=forecast,
        previous=previous,
    )
    worded = _word(user, gateway, db, facts, depart, back, verdict)
    return {
        "verdict": verdict,
        "findings": findings,
        "weather": forecast,
        "plan": worded.plan,
        "worded_by": worded.worded_by,
    }


def _load(user: User, trip_id: UUID) -> dict[str, Any]:
    with as_user(user) as conn:
        row = conn.execute(
            f"select {_COLUMNS} from public.trip_plans where id = %s",  # noqa: S608
            [trip_id],
        ).fetchone()
    if row is None:
        raise _not_found()
    return row


Gateway = Annotated[ModelGateway, Depends(get_gateway)]
Weather = Annotated[weather.WeatherService, Depends(weather.get_weather)]
Today = Annotated[date, Depends(dubai_today)]


@router.post("/trip-plans", status_code=201)
def create_trip_plan(
    body: TripPlanCreate, user: User, gateway: Gateway, service: Weather, today: Today
) -> Any:
    if body.back < today:
        return api_error(422, "trip_in_past", "That trip has already ended.")
    wanted = [str(p) for p in body.people]
    db = _facts_from_db(user, wanted)
    refused = _out_of_scope(body.purpose, db["all_names"])
    if refused:
        return refused
    destination = body.destination.model_dump()
    new = _compose(
        user,
        gateway,
        service,
        today,
        db,
        destination=destination,
        depart=body.depart,
        back=body.back,
        purpose=body.purpose,
    )
    with as_user(user) as conn:
        row = conn.execute(
            f"""insert into public.trip_plans
                  (user_id, destination, depart, back, people, purpose, verdict, findings,
                   weather, plan, worded_by)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                returning {_COLUMNS}""",  # noqa: S608
            [
                user.id,
                Jsonb(destination),
                body.depart,
                body.back,
                wanted,
                body.purpose,
                new["verdict"],
                Jsonb(new["findings"]),
                Jsonb(new["weather"]),
                Jsonb(new["plan"]),
                new["worded_by"],
            ],
        ).fetchone()
    return _row_out(row)


@router.get("/trip-plans")
def list_trip_plans(user: User, today: Today) -> dict[str, Any]:
    with as_user(user) as conn:
        rows = conn.execute(
            f"""select {_COLUMNS} from public.trip_plans
                 where back >= %s order by depart, created_at""",  # noqa: S608
            [today - timedelta(days=7)],
        ).fetchall()
    return {"trips": [_row_out(r) for r in rows]}


@router.get("/trip-plans/{trip_id}")
def get_trip_plan(trip_id: UUID, user: User) -> dict[str, Any]:
    return _row_out(_load(user, trip_id))


@router.post("/trip-plans/{trip_id}/revise")
def revise_trip_plan(
    trip_id: UUID, body: Revise, user: User, gateway: Gateway, service: Weather, today: Today
) -> Any:
    row = _load(user, trip_id)
    db = _facts_from_db(user, [str(p) for p in row["people"] or []])
    refused = _out_of_scope(body.feedback, db["all_names"])
    if refused:
        return refused
    new = _compose(
        user,
        gateway,
        service,
        today,
        db,
        destination=row["destination"],
        depart=row["depart"],
        back=row["back"],
        purpose=row["purpose"],
        feedback=body.feedback,
        previous=row["plan"],
    )
    with as_user(user) as conn:
        updated = conn.execute(
            f"""update public.trip_plans
                   set verdict = %s, findings = %s, weather = %s, plan = %s, worded_by = %s,
                       feedback = %s, revision = revision + 1, status = 'draft',
                       approved_at = null
                 where id = %s
             returning {_COLUMNS}""",  # noqa: S608
            [
                new["verdict"],
                Jsonb(new["findings"]),
                Jsonb(new["weather"]),
                Jsonb(new["plan"]),
                new["worded_by"],
                body.feedback,
                trip_id,
            ],
        ).fetchone()
    if updated is None:
        raise _not_found()
    return _row_out(updated)


@router.post("/trip-plans/{trip_id}/approve")
def approve_trip_plan(trip_id: UUID, user: User) -> dict[str, Any]:
    with as_user(user) as conn:
        row = conn.execute(
            f"""update public.trip_plans set status = 'approved', approved_at = now()
                 where id = %s and status = 'draft'
             returning {_COLUMNS}""",  # noqa: S608
            [trip_id],
        ).fetchone()
    return _row_out(row) if row else _row_out(_load(user, trip_id))  # already approved: same


@router.delete("/trip-plans/{trip_id}", status_code=204)
def delete_trip_plan(trip_id: UUID, user: User) -> None:
    with as_user(user) as conn:
        gone = conn.execute(
            "delete from public.trip_plans where id = %s returning id", [trip_id]
        ).fetchone()
    if gone is None:
        raise _not_found()
