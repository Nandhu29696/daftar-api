"""Ask Daftar (D-054): questions about your own documents and plan.

Out-of-scope requests (payments, filings, legal advice, forged documents, other people's data)
are declined in code with the official channel to use, before anything reaches a model, and
need no consent. An answer needs server-processing consent, because the question goes to the
model with a summary of the user's documents (types, people, dates; never numbers or photos).
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, ValidationError

from app.agents import assistant, scope
from app.auth import User
from app.consent import require_consent
from app.db import as_service, as_user
from app.errors import api_error
from app.gateway import GatewayError, GatewayResult, ModelGateway, get_gateway
from app.routers.documents import dubai_today

router = APIRouter(tags=["ask"])


class AskRequest(BaseModel):
    message: str = Field(min_length=1, max_length=assistant.MAX_QUESTION_CHARS)


class ChannelOut(BaseModel):
    name: str
    urls: list[str]


class AskReply(BaseModel):
    kind: Literal["answer", "decline"]
    text: str
    category: str | None = Field(default=None, description="Why it was declined")
    channel: ChannelOut | None = Field(default=None, description="Where to go instead")


def _people(user: User) -> list[dict]:
    with as_user(user) as conn:
        return conn.execute(
            "select id, name, relation from public.people order by created_at"
        ).fetchall()


def _context(user: User, people: list[dict]) -> dict:
    """What the model may see: names, types, dates, statuses. No numbers, no photos."""
    names = {p["id"]: p["name"] for p in people}
    with as_user(user) as conn:
        documents = conn.execute(
            """select person_id, type::text as type, expiry_date, status::text as status
               from public.documents where status <> 'archived'
               order by expiry_date nulls first"""
        ).fetchall()
        plan = conn.execute(
            """select summary from public.plans where status in ('proposed', 'approved')
               order by created_at desc limit 1"""
        ).fetchone()
        actions = conn.execute(
            """select a.title, a.payload->>'date' as date, a.status::text as status
               from public.actions a join public.plans p on p.id = a.plan_id
               where p.status in ('proposed', 'approved') order by a.step_order"""
        ).fetchall()
    return {
        "people": [{"name": p["name"], "relation": p["relation"]} for p in people],
        "documents": [
            {
                "person": names.get(d["person_id"], ""),
                "type": d["type"],
                "expiry_date": d["expiry_date"].isoformat() if d["expiry_date"] else None,
                "status": d["status"],
            }
            for d in documents
        ],
        "plan_summary": plan["summary"] if plan else None,
        "plan": actions,
    }


def _log_run(user: User, run: GatewayResult | None, outcome: str) -> None:
    with as_service("agent:assistant") as conn:
        conn.execute(
            """insert into public.agent_runs
                 (user_id, agent, model, tokens_in, tokens_out, cost_aed, latency_ms, outcome,
                  trace_id)
               values (%s, 'assistant', %s, %s, %s, %s, %s, %s, %s)""",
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


def _out(reply: assistant.Reply) -> dict:
    channel = reply.channel
    return {
        "kind": reply.kind,
        "text": reply.text,
        "category": reply.category,
        "channel": {"name": channel.name, "urls": channel.urls} if channel else None,
    }


@router.post("/ask", response_model=AskReply)
async def ask(
    body: AskRequest,
    user: User,
    gateway: Annotated[ModelGateway, Depends(get_gateway)],
    today: Annotated[date, Depends(dubai_today)],
) -> dict:
    people = await run_in_threadpool(_people, user)
    refused = scope.check(body.message, [p["name"] for p in people])
    if refused:
        await run_in_threadpool(_log_run, user, None, "declined")
        return _out(assistant.decline(refused))

    require_consent("server_processing")(user)  # raises consent_required
    context = await run_in_threadpool(_context, user, people)
    try:
        reply = await run_in_threadpool(assistant.answer, gateway, body.message, context, today)
    except (GatewayError, ValueError, ValidationError):
        await run_in_threadpool(_log_run, user, None, "error")
        return api_error(
            503, "assistant_unavailable", "Ask isn't working right now. Try again soon."
        )
    outcome = "declined" if reply.kind == "decline" else reply.run.outcome if reply.run else "ok"
    await run_in_threadpool(_log_run, user, reply.run, outcome)
    return _out(reply)
