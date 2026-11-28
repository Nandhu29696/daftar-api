"""Every golden case with an expected plan order must match planner_core exactly.

The expected orders in eval/cases were written by hand from the rules, so this checks the code
against the cases and the cases against the code.
"""

from datetime import date
from pathlib import Path

import pytest
import yaml

from app.agents.planner_core import build_plan
from app.agents.schemas import DocType, DocumentFacts
from tests.seed_rules import SEED_RULES

CASES_DIR = Path(__file__).resolve().parents[1] / "eval" / "cases"
CASES = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted(CASES_DIR.glob("*.yaml"))]
PLAN_CASES = [c for c in CASES if c["expected"]["plan_order"] is not None]


def test_there_are_41_cases() -> None:
    assert len(CASES) == 41  # 001-040 + 041 (D-061, typed injection)
    assert len(PLAN_CASES) == 12


@pytest.mark.parametrize("case", PLAN_CASES, ids=[c["id"] for c in PLAN_CASES])
def test_plan_order_matches(case: dict) -> None:
    expected = case["expected"]
    facts = [
        DocumentFacts(
            document_id=entry["id"],
            person_id=entry["person"],
            doc_type=DocType(expected["documents"][entry["id"]]["doc_type"]),
            expiry_date=date.fromisoformat(
                expected["documents"][entry["id"]]["fields"]["expiry_date"]
            ),
        )
        for entry in case["input"]["documents"]
    ]
    plan = build_plan(
        facts,
        SEED_RULES,
        date.fromisoformat(case["input"]["today"]),
        emirate=case["input"]["emirate"],
    )
    assert [s.document_id for s in plan.steps] == expected["plan_order"]
    assert sorted(q.missing.value for q in plan.questions) == sorted(expected["questions"])
    assert [s.document_id for s in plan.steps if s.overdue] == expected["overdue"]
