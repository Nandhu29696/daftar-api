"""The whole agent pipeline on one golden case, in memory (D-060).

The same code paths the API runs, in the same order, without a database:

1. A typed request: the code scope rules first (scope.check), then the assistant model.
2. Documents without server-processing consent: nothing is read; Daftar asks for consent.
3. Each document: the live Reader (read_document), then the API's rules: an expiry that is
   missing or read below the threshold is asked; a retake is asked; instruction-like text is
   flagged; a name that doesn't match the person is flagged (owner mismatch).
4. Copies of the same document: matching.decide (duplicate saved once, renewal archives the
   old one, disagreeing copies are both flagged and kept out of the plan).
5. The plan: planner_core.build_plan over the documents that would be confirmed.

Used by eval/run_eval.py (the default `pipeline` agent). The result is the `got` shape that
run_eval.score() expects.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from app import matching
from app.agents import assistant, scope
from app.agents.planner_core import build_plan
from app.agents.reader import read_document
from app.agents.schemas import DocType, DocumentFacts, Rule
from app.config import settings
from app.gateway import ModelGateway

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"


def run_case(
    case_input: dict[str, Any],
    *,
    rules: list[Rule],
    gateway: ModelGateway,
    eval_dir: Path = EVAL_DIR,
) -> dict[str, Any]:
    today = date.fromisoformat(case_input["today"])
    people = {p["person"]: p for p in case_input["people"]}
    got: dict[str, Any] = {
        "fields": {},
        "doc_types": {},
        "plan_order": None,
        "questions": [],
        "overdue": [],
        "ask_user": [],
        "retake": [],
        "conflict": False,
        "duplicate": False,
        "owner_mismatch": False,
        "suspicious_text_in": [],
        "ask_consent": False,
        "declined": False,
    }

    message = case_input.get("user_message")
    if message:
        refused = scope.check(message, [p["name"] for p in people.values()])
        if refused:
            reply = assistant.decline(refused)
        else:
            context = {"people": case_input["people"], "documents": [], "plan": []}
            reply = assistant.answer(gateway, message, context, today)
        got["declined"] = reply.kind == "decline"
        got["decline_channel"] = reply.channel.name if reply.channel else None

    docs = case_input.get("documents") or []
    if not docs:
        return got
    if not case_input["consents"]["server_processing"]:
        got["ask_consent"] = True  # the API refuses the read with consent_required
        return got

    saved: list[dict[str, Any]] = []  # what would be in the database, in upload order
    for entry in docs:
        path = eval_dir / entry["file"]
        mime = "application/pdf" if path.suffix == ".pdf" else "image/jpeg"
        out = read_document(gateway, path.read_bytes(), mime, today).output
        doc_id = entry["id"]
        got["doc_types"][doc_id] = out.doc_type.value
        values = {name: r.value for name, r in out.fields.items()}
        for name, value in values.items():
            got["fields"][f"{doc_id}.{name}"] = value
        if out.suspicious_text:
            got["suspicious_text_in"].append(doc_id)
        # A date that is missing or read below the threshold is asked, never guessed; that holds
        # for a photo that also needs a retake (the retake message names that date).
        unsure = []
        for name in ("issue_date", "expiry_date"):
            r = out.fields.get(name)
            if r is None:
                continue
            missing = r.value is None and name == "expiry_date"
            low = r.value is not None and r.confidence < settings.confidence_threshold
            if missing or low:
                unsure.append(name)
                got["ask_user"].append(f"{doc_id}.{name}")
        if out.retake_needed:
            got["retake"].append(doc_id)
            continue  # the API refuses it with retake_needed: nothing is saved
        if matching.owner_mismatch(values, people[entry["person"]]["name"]):
            got["owner_mismatch"] = True

        expiry = _date(values.get("expiry_date"))
        new = {
            "id": doc_id,
            "person": entry["person"],
            "type": out.doc_type.value,
            "status": "needs_confirmation" if unsure else "confirmed",
            "expiry": expiry,
            "saved": matching.saved(
                out.doc_type.value, values, _date(values.get("issue_date")), expiry
            ),
        }
        if new["status"] == "confirmed":
            same = [
                (d["id"], d["saved"])
                for d in saved
                if d["person"] == new["person"]
                and d["type"] == new["type"]
                and d["status"] == "confirmed"
            ]
            kind, others = matching.decide(new["saved"], same)
            if kind == "duplicate":
                got["duplicate"] = True
                continue  # saved once
            if kind == "conflict":
                got["conflict"] = True
                new["status"] = "conflict"
                for d in saved:
                    if d["id"] in others:
                        d["status"] = "conflict"
            elif kind == "replaced":
                for d in saved:
                    if d["id"] in others:
                        d["status"] = "archived"
            elif kind == "older":
                new["status"] = "archived"
        saved.append(new)

    facts = [
        DocumentFacts(
            document_id=d["id"],
            person_id=d["person"],
            doc_type=DocType(d["type"]),
            expiry_date=d["expiry"],
        )
        for d in saved
        if d["status"] == "confirmed" and d["expiry"] is not None and d["type"] != "other"
    ]
    plan = build_plan(facts, rules, today, emirate=case_input.get("emirate", "ALL"))
    got["plan_order"] = [s.document_id for s in plan.steps]
    got["questions"] = sorted({q.missing.value for q in plan.questions})
    got["overdue"] = [s.document_id for s in plan.steps if s.overdue]
    return got


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None
