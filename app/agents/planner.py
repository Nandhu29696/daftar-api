"""Planner agent (D-035): turns due deadlines into a proposed plan the user approves.

Order is computed in code (planner_core.build_plan, from the verified rules table). The model
only words it: a short summary, a title and a reason per step, a checklist and, where useful, a
draft message. Code then decides which actions exist and on which dates, so a model mistake
can't move a date or add an action the rules don't call for. If the model fails, plain wording
from code is used: a plan always comes out.

A new plan replaces the active one only when its steps change (documents or due dates). The
user's decisions on actions that are the same in the new plan are kept.

Runs as the service role (`agent:planner` in the audit log). Callers: the Watcher for users with
something in window, and POST /plan/refresh after the user adds or confirms a document.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from app.agents.planner_core import LABELS, RuleCycleError, build_plan
from app.agents.schemas import DocType, DocumentFacts, Plan, Rule
from app.config import settings
from app.db import as_service
from app.gateway import GatewayError, GatewayResult, ModelGateway, get_gateway

log = logging.getLogger("daftar.planner")

PROMPT = (Path(__file__).parent / "prompts" / "planner.md").read_text(encoding="utf-8")

# E-020: kinds a user may let go ahead without asking. Private to the user; never a message.
AUTO_APPROVABLE = frozenset({"reminder", "checklist", "calendar_event"})

# Who a draft message may go to, by renewal. Anything else the model proposes is dropped.
DRAFT_TO: dict[DocType, str] = {
    DocType.RESIDENCE_VISA: "hr",
    DocType.HEALTH_INSURANCE: "insurer",
    DocType.TENANCY_CONTRACT: "landlord",
}
# E-013: appointments a renewal needs. Daftar says when to book and links the official booking
# channel; the user books. `verified` = the exact page was checked (28 Nov 2026).
APPOINTMENTS: dict[DocType, list[dict[str, Any]]] = {
    DocType.RESIDENCE_VISA: [
        {
            "appointment": "medical_fitness",
            "title": "Book the medical fitness test",
            "note": "Most residence renewals need a medical fitness result. Book it before the "
            "visa application; the result is sent to you by email and SMS.",
            "links": [
                {
                    "label": "Dubai: DHA medical fitness (website, DHA app or 800DHA)",
                    "url": "https://www.dha.gov.ae",
                    "verified": False,
                },
                {
                    "label": "Other emirates: EHS medical fitness for residency",
                    "url": "https://www.ehs.gov.ae/EN/services/services-directory/"
                    "examination-of-medical-fitness-for-residency-visa",
                    "verified": True,
                },
            ],
        }
    ],
    DocType.EMIRATES_ID: [
        {
            "appointment": "biometrics",
            "title": "Book fingerprints if ICP asks",
            "note": "After paying the Emirates ID renewal, ICP may ask for fingerprints and a "
            "photo (over 15s). Book that appointment in the ICP app or website; not every "
            "centre takes residents.",
            "links": [
                {
                    "label": "ICP: appointments and centres",
                    "url": "https://icp.gov.ae/en/faq/",
                    "verified": True,
                },
            ],
        }
    ],
}

OFFICIAL_CHANNEL: dict[DocType, str] = {
    DocType.RESIDENCE_VISA: "ICP or GDRFA",
    DocType.EMIRATES_ID: "ICP",
    DocType.PASSPORT: "your country's embassy or consulate",
    DocType.TENANCY_CONTRACT: "the Ejari system",
    DocType.HEALTH_INSURANCE: "your insurer",
}


# --- What the model returns ----------------------------------------------------------------


class WordedAction(BaseModel):
    kind: Literal["calendar_event", "reminder", "draft_message"]
    title: str = ""
    to: str | None = None
    subject: str | None = None
    body: str | None = None


class WordedStep(BaseModel):
    order: int
    title: str = Field(max_length=120)
    why_this_order: str = Field(default="", max_length=400)
    checklist: list[str] = []
    actions: list[WordedAction] = []


class PlannerOutput(BaseModel):
    summary: str = Field(max_length=800)
    steps: list[WordedStep]
    questions: list[str] = []


# --- Result --------------------------------------------------------------------------------


@dataclass
class PlanResult:
    plan_id: str | None
    changed: bool
    worded_by: Literal["model", "code", "none"]
    steps: int


def _signature(plan: Plan) -> list[list[str]]:
    return sorted([s.document_id, s.due_date.isoformat()] for s in plan.steps)


def fallback_wording(plan: Plan) -> PlannerOutput:
    """Plain wording from code, used when the model can't answer."""
    steps = []
    for s in plan.steps:
        label = LABELS[s.doc_type]
        title = f"Renew the {label}" + (" (overdue)" if s.overdue else "")
        why = s.reason
        if s.after:
            why = f"After the {', '.join(LABELS[a] for a in s.after)}. " + why
        if s.simulated:
            why += " (rule not yet confirmed with the issuing authority)"
        steps.append(WordedStep(order=s.order, title=title, why_this_order=why))
    first = plan.steps[0] if plan.steps else None
    summary = (
        f"{len(plan.steps)} renewal(s) to plan. Start with the {LABELS[first.doc_type]} "
        f"by {first.start_by.day} {first.start_by:%b}."
        if first
        else "Nothing needs renewing yet."
    )
    if any(s.overdue for s in plan.steps):
        summary += " Something is already overdue, and fines may apply."
    return PlannerOutput(
        summary=summary, steps=steps, questions=[q.question for q in plan.questions]
    )


def word_plan(
    plan: Plan, language: str, gateway: ModelGateway | None = None
) -> tuple[PlannerOutput, GatewayResult | None, Literal["model", "code"]]:
    """Asks the model for the words; falls back to code if it fails or breaks the order."""
    payload = {
        "today": plan.today.isoformat(),
        "language": language,
        "steps": [
            s.model_dump(mode="json", exclude={"person_id", "document_id"}) for s in plan.steps
        ],
        "questions": [q.question for q in plan.questions],
    }
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    try:
        out, run = (gateway or get_gateway()).chat_json("planner", messages, PlannerOutput)
    except (GatewayError, ValueError, ValidationError) as err:
        log.warning("Planner wording fell back to code: %s", type(err).__name__)
        return fallback_wording(plan), None, "code"
    if [s.order for s in out.steps] != [s.order for s in plan.steps]:
        log.warning("Planner model changed the steps; using code wording")
        return fallback_wording(plan), run, "code"
    return out, run, "model"


def build_actions(plan: Plan, words: PlannerOutput) -> list[dict[str, Any]]:
    """The actions to propose. Kinds and dates come from code; text from the model."""
    by_order = {w.order: w for w in words.steps}
    actions: list[dict[str, Any]] = []
    for step in plan.steps:
        w = by_order[step.order]
        label = LABELS[step.doc_type]
        base = {
            "step": step.order,
            "step_title": w.title,
            "why": w.why_this_order,
            "document_id": step.document_id,
            "doc_type": step.doc_type.value,
            "due_date": step.due_date.isoformat(),
            "simulated": step.simulated,
            "official_channel": OFFICIAL_CHANNEL.get(step.doc_type),
        }
        start = next((a.title for a in w.actions if a.kind == "calendar_event" and a.title), None)
        actions.append(
            {
                "kind": "calendar_event",
                "title": start or f"Start the {label} renewal",
                "payload": {**base, "date": step.start_by.isoformat()},
            }
        )
        for appt in APPOINTMENTS.get(step.doc_type, []):
            actions.append(
                {
                    "kind": "calendar_event",
                    "title": appt["title"],
                    "payload": {
                        **base,
                        "date": step.start_by.isoformat(),
                        "appointment": appt["appointment"],
                        "note": appt["note"],
                        "links": appt["links"],
                    },
                }
            )
        remind_on = max(step.due_date - timedelta(days=7), plan.today)
        if remind_on > step.start_by:
            title = next((a.title for a in w.actions if a.kind == "reminder" and a.title), None)
            actions.append(
                {
                    "kind": "reminder",
                    "title": title or f"Check the {label} renewal is done",
                    "payload": {**base, "date": remind_on.isoformat()},
                }
            )
        items = [i for i in w.checklist if i.strip()][:10]
        if items:
            actions.append(
                {
                    "kind": "checklist",
                    "title": f"Have ready for the {label}",
                    "payload": {**base, "items": items},
                }
            )
        allowed_to = DRAFT_TO.get(step.doc_type)
        draft = next(
            (a for a in w.actions if a.kind == "draft_message" and a.to == allowed_to and a.body),
            None,
        )
        if allowed_to and draft:
            actions.append(
                {
                    "kind": "draft_message",
                    "title": draft.title
                    or f"Message to {allowed_to.upper() if allowed_to == 'hr' else allowed_to}",
                    "payload": {
                        **base,
                        "to": allowed_to,
                        "subject": draft.subject or "",
                        "body": draft.body,
                    },
                }
            )
    return actions


def _action_key(a: dict[str, Any]) -> tuple:
    """One action of each kind per renewal (and per appointment, E-013), so kind + document +
    due date identifies it across plans, even after the user edited its date (D-041)."""
    p = a["payload"]
    return (a["kind"], p.get("document_id"), p.get("due_date"), p.get("appointment"))


EDITABLE = ("date", "subject", "body", "items")


def carry_over(new: dict[str, Any], prev: dict[str, Any] | None) -> dict[str, Any]:
    """The user's edits (D-041) survive a replan of the same renewal."""
    if not prev or not prev["payload"].get("edited"):
        return new
    payload = dict(new["payload"])
    for key in EDITABLE:
        if key in prev["payload"]:
            payload[key] = prev["payload"][key]
    if payload.get("date") and payload["date"] > payload["due_date"]:
        payload["date"] = new["payload"].get("date")  # an edit can't outlive the expiry
    payload["edited"] = True
    return {**new, "title": prev["title"], "payload": payload}


# --- Database ------------------------------------------------------------------------------


def _facts(conn, user_id: str) -> tuple[list[DocumentFacts], list[Rule], str]:
    docs = conn.execute(
        """select d.id::text as document_id, d.person_id::text as person_id,
                  d.type::text as doc_type, d.expiry_date
           from public.documents d join public.people p on p.id = d.person_id
           where p.owner_user_id = %s and d.status = 'confirmed' and d.expiry_date is not null""",
        [user_id],
    ).fetchall()
    rules = conn.execute(
        """select doc_type::text, depends_on::text[] as depends_on, renew_window_days,
                  min_validity_days, emirate, verified, source_url from public.rules"""
    ).fetchall()
    lang = conn.execute(
        "select language, auto_approve from public.users where id = %s", [user_id]
    ).fetchone()
    return (
        [DocumentFacts(**d) for d in docs],
        [Rule(**r) for r in rules],
        (lang or {}).get("language", "en"),
    )


def _active(conn, user_id: str) -> tuple[dict | None, list[dict]]:
    plan = conn.execute(
        """select id, summary from public.plans
           where user_id = %s and status in ('proposed', 'approved')""",
        [user_id],
    ).fetchone()
    if not plan:
        return None, []
    actions = conn.execute(
        """select kind::text, title, payload, status::text, approved_at, rejected_at,
                  executed_at
           from public.actions where plan_id = %s""",
        [plan["id"]],
    ).fetchall()
    return plan, actions


def plan_for_user(
    user_id: str,
    today: date,
    *,
    gateway: ModelGateway | None = None,
    force: bool = False,
) -> PlanResult:
    from app.agents.watcher import sync_deadlines  # avoid an import cycle

    with as_service("agent:planner") as conn:
        sync_deadlines(conn, today, [user_id])
        docs, rules, language = _facts(conn, user_id)
        old_plan, old_actions = _active(conn, user_id)

    try:
        plan = build_plan(docs, rules, today, emirate=settings.default_emirate)
    except RuleCycleError:
        log.exception("Rules table has a cycle")
        raise

    old_sig = sorted(
        {(a["payload"].get("document_id"), a["payload"].get("due_date")) for a in old_actions}
    )
    new_sig = [tuple(x) for x in _signature(plan)]
    if not force and old_plan is not None and old_sig == new_sig:
        return PlanResult(
            str(old_plan["id"]), changed=False, worded_by="none", steps=len(plan.steps)
        )
    if not plan.steps and old_plan is None:
        return PlanResult(None, changed=False, worded_by="none", steps=0)

    if plan.steps:
        words, run, source = word_plan(plan, language, gateway)
    else:
        words, run, source = fallback_wording(plan), None, "code"
    actions = build_actions(plan, words)
    summary = words.summary
    if words.questions:
        summary += "\n\n" + "\n".join(f"• {q}" for q in words.questions)

    # Keep the user's decisions and edits on actions that are unchanged.
    previous = {_action_key(a): a for a in old_actions}
    with as_service("agent:planner") as conn:
        if old_plan is not None:
            conn.execute(
                "update public.plans set status = 'superseded' where id = %s", [old_plan["id"]]
            )
        plan_id = None
        if plan.steps:
            plan_id = conn.execute(
                """insert into public.plans (user_id, status, summary)
                   values (%s, 'proposed', %s) returning id""",
                [user_id, summary],
            ).fetchone()["id"]
            auto = AUTO_APPROVABLE & set(
                (
                    conn.execute(
                        "select auto_approve from public.users where id = %s", [user_id]
                    ).fetchone()
                    or {}
                ).get("auto_approve")
                or []
            )
            for n, a in enumerate(actions, start=1):
                prev = previous.get(_action_key(a))
                a = carry_over(a, prev)
                status = prev["status"] if prev and prev["status"] != "failed" else "proposed"
                if prev is None and a["kind"] in auto:
                    a = {**a, "payload": {**a["payload"], "auto_approved": True}}
                row = conn.execute(
                    """insert into public.actions
                         (plan_id, deadline_id, step_order, kind, title, payload, status,
                          approved_at, rejected_at, executed_at)
                       values (%s,
                               (select id from public.deadlines
                                where document_id = %s and due_date = %s),
                               %s, %s, %s, %s, %s, %s, %s, %s)
                       returning id""",
                    [
                        plan_id,
                        a["payload"]["document_id"],
                        a["payload"]["due_date"],
                        n,
                        a["kind"],
                        a["title"],
                        json.dumps(a["payload"], ensure_ascii=False),
                        status,
                        prev["approved_at"] if status in ("approved", "done") else None,
                        prev["rejected_at"] if status == "rejected" else None,
                        prev["executed_at"] if status == "done" else None,
                    ],
                ).fetchone()
                if prev is None and a["kind"] in auto:
                    # A separate step, so the audit log shows Daftar approving it under the
                    # user's setting, never "you approved".
                    conn.execute(
                        """update public.actions set status = 'approved', approved_at = now()
                           where id = %s""",
                        [row["id"]],
                    )
        conn.execute(
            """insert into public.agent_runs
                 (user_id, agent, model, tokens_in, tokens_out, cost_aed, latency_ms, outcome,
                  trace_id)
               values (%s, 'planner', %s, %s, %s, %s, %s, %s, %s)""",
            [
                user_id,
                run.model if run else None,
                run.tokens_in if run else 0,
                run.tokens_out if run else 0,
                run.cost_aed if run else 0,
                run.latency_ms if run else None,
                run.outcome if run else ("error" if plan.steps else "ok"),
                run.trace_id if run else None,
            ],
        )
    return PlanResult(
        str(plan_id) if plan_id else None,
        changed=True,
        worded_by=source,
        steps=len(plan.steps),
    )
