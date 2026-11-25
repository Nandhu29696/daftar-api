"""Deterministic renewal ordering (tracker D-025, used by the Planner in D-035).

The order of a plan is computed here from the rules table, never by the model, so it is the same
on every run and can be tested exactly. The model only explains the plan in plain words.

A document goes into the plan when either
  * its renewal window (expiry minus the rule's renew_window_days) opens within the watch
    window (default 60 days). A passport with a 180-day window joins the plan about 8 months
    before it expires, an Emirates ID about 3 months before; or
  * a renewal already in the plan depends on it and it will not stay valid long enough
    (its rule's min_validity_days past the dependent's due date).
A dependency that is missing altogether becomes a question for the user, not a guess.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable
from datetime import date, timedelta

from app.agents.schemas import DocType, DocumentFacts, Plan, PlanQuestion, PlanStep, Rule

LABELS = {
    DocType.EMIRATES_ID: "Emirates ID",
    DocType.RESIDENCE_VISA: "residence visa",
    DocType.TENANCY_CONTRACT: "tenancy contract",
    DocType.HEALTH_INSURANCE: "health insurance",
    DocType.PASSPORT: "passport",
    DocType.VEHICLE_REGISTRATION: "vehicle registration",
    DocType.DRIVING_LICENCE: "driving licence",
    DocType.OTHER: "document",
}


class RuleCycleError(ValueError):
    """The rules table says A needs B and B needs A. Fix the table; never guess an order."""


def rules_for(rules: Iterable[Rule], emirate: str) -> dict[DocType, Rule]:
    """Emirate-specific rules override the ALL rule for the same document type."""
    chosen: dict[DocType, Rule] = {}
    for rule in rules:
        if rule.emirate == "ALL":
            chosen.setdefault(rule.doc_type, rule)
    for rule in rules:
        if rule.emirate == emirate:
            chosen[rule.doc_type] = rule
    return chosen


def build_plan(
    documents: list[DocumentFacts],
    rules: Iterable[Rule],
    today: date,
    emirate: str = "ALL",
    watch_window_days: int = 60,
) -> Plan:
    table = rules_for(rules, emirate)
    fallback = Rule(doc_type=DocType.OTHER, renew_window_days=30)

    # Latest document per (person, type) wins: an older copy of a renewed document is history.
    latest: dict[tuple[str, DocType], DocumentFacts] = {}
    for doc in documents:
        key = (doc.person_id, doc.doc_type)
        if key not in latest or doc.expiry_date > latest[key].expiry_date:
            latest[key] = doc

    horizon = today + timedelta(days=watch_window_days)

    def window_opens(key: tuple[str, DocType]) -> date:
        rule = table.get(key[1], fallback)
        return latest[key].expiry_date - timedelta(days=rule.renew_window_days)

    in_plan: dict[tuple[str, DocType], str] = {
        key: (
            f"Expires on {doc.expiry_date:%d %b %Y}; "
            f"renewal can start from {window_opens(key):%d %b %Y}."
        )
        for key, doc in latest.items()
        if window_opens(key) <= horizon
    }
    questions: dict[tuple[str, DocType], PlanQuestion] = {}

    # Pull in dependencies that will not stay valid long enough. Repeat until nothing changes,
    # since a pulled-in renewal can have dependencies of its own.
    changed = True
    while changed:
        changed = False
        for person_id, doc_type in list(in_plan):
            rule = table.get(doc_type, fallback)
            due = latest[(person_id, doc_type)].expiry_date
            for dep_type in rule.depends_on:
                dep_key = (person_id, dep_type)
                if dep_key in in_plan:
                    continue
                dep_doc = latest.get(dep_key)
                if dep_doc is None:
                    questions.setdefault(
                        dep_key,
                        PlanQuestion(
                            person_id=person_id,
                            missing=dep_type,
                            needed_for=doc_type,
                            question=(
                                f"Renewing the {LABELS[doc_type]} needs a valid "
                                f"{LABELS[dep_type]}. "
                                f"Can you add a photo of it?"
                            ),
                        ),
                    )
                    continue
                need_until = due + timedelta(days=table.get(dep_type, fallback).min_validity_days)
                if dep_doc.expiry_date < need_until:
                    in_plan[dep_key] = (
                        f"The {LABELS[doc_type]} renewal needs it valid until "
                        f"{need_until:%d %b %Y}; it expires on {dep_doc.expiry_date:%d %b %Y}."
                    )
                    changed = True

    # Topological order over dependencies inside the plan; ties broken by earliest start date.
    blockers: dict[tuple[str, DocType], set[tuple[str, DocType]]] = {
        key: {
            (key[0], dep)
            for dep in table.get(key[1], fallback).depends_on
            if (key[0], dep) in in_plan
        }
        for key in in_plan
    }
    dependents: dict[tuple[str, DocType], list[tuple[str, DocType]]] = {k: [] for k in in_plan}
    for key, deps in blockers.items():
        for dep in deps:
            dependents[dep].append(key)

    remaining = {key: len(deps) for key, deps in blockers.items()}
    ready = [
        (window_opens(k), latest[k].expiry_date, k[1].value, k[0], k)
        for k, n in remaining.items()
        if n == 0
    ]
    heapq.heapify(ready)

    steps: list[PlanStep] = []
    while ready:
        start, due, _, _, key = heapq.heappop(ready)
        rule = table.get(key[1], fallback)
        steps.append(
            PlanStep(
                order=len(steps) + 1,
                person_id=key[0],
                document_id=latest[key].document_id,
                doc_type=key[1],
                due_date=due,
                start_by=max(start, today),
                overdue=due < today,
                after=sorted(dep[1] for dep in blockers[key]),
                reason=in_plan[key],
                simulated=not rule.verified,
            )
        )
        for nxt in dependents[key]:
            remaining[nxt] -= 1
            if remaining[nxt] == 0:
                heapq.heappush(
                    ready, (window_opens(nxt), latest[nxt].expiry_date, nxt[1].value, nxt[0], nxt)
                )

    if len(steps) != len(in_plan):
        stuck = sorted(k[1].value for k, n in remaining.items() if n > 0)
        raise RuleCycleError(f"Rules form a cycle between: {', '.join(stuck)}")

    return Plan(today=today, steps=steps, questions=list(questions.values()))
