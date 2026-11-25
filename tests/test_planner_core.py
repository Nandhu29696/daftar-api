from datetime import date

import pytest

from app.agents.planner_core import RuleCycleError, build_plan
from app.agents.schemas import DocType, DocumentFacts, FieldReading, ReaderOutput, Rule
from tests.seed_rules import SEED_RULES

RULES = SEED_RULES
TODAY = date(2026, 12, 1)
ME = "person-self"


def doc(doc_type: DocType, expiry: str, person: str = ME) -> DocumentFacts:
    return DocumentFacts(
        document_id=f"{person}-{doc_type.value}",
        person_id=person,
        doc_type=doc_type,
        expiry_date=date.fromisoformat(expiry),
    )


def test_visa_before_emirates_id() -> None:
    """Golden case 001: the Emirates ID expires later but still waits for the visa."""
    plan = build_plan(
        [
            doc(DocType.EMIRATES_ID, "2027-01-20"),
            doc(DocType.RESIDENCE_VISA, "2027-01-15"),
            doc(DocType.HEALTH_INSURANCE, "2027-06-30"),
            doc(DocType.PASSPORT, "2030-05-01"),
        ],
        RULES,
        TODAY,
    )
    assert plan.order == ["residence_visa", "emirates_id"]
    assert plan.steps[1].after == [DocType.RESIDENCE_VISA]
    assert plan.questions == []


def test_dependency_order_beats_earlier_expiry() -> None:
    """The Emirates ID expires first, but cannot be renewed before the visa."""
    plan = build_plan(
        [
            doc(DocType.EMIRATES_ID, "2026-12-20"),
            doc(DocType.RESIDENCE_VISA, "2027-01-10"),
            doc(DocType.HEALTH_INSURANCE, "2027-06-30"),
            doc(DocType.PASSPORT, "2030-05-01"),
        ],
        RULES,
        TODAY,
    )
    assert plan.order == ["residence_visa", "emirates_id"]


def test_short_passport_is_pulled_in_first() -> None:
    """Passport's own renewal window is not open yet, but the visa needs it valid longer."""
    rules = [
        *[r for r in RULES if r.doc_type != DocType.PASSPORT],
        Rule(doc_type=DocType.PASSPORT, renew_window_days=60, min_validity_days=180),
    ]
    plan = build_plan(
        [
            doc(DocType.RESIDENCE_VISA, "2027-01-15"),
            doc(DocType.HEALTH_INSURANCE, "2027-06-30"),
            doc(DocType.PASSPORT, "2027-05-01"),
        ],
        rules,
        TODAY,
    )
    assert plan.order == ["passport", "residence_visa"]
    assert "valid until" in plan.steps[0].reason


def test_passport_window_opens_within_watch_window() -> None:
    """Seed rule: passports enter the plan 180 days before expiry (golden case 022)."""
    plan = build_plan([doc(DocType.PASSPORT, "2027-05-20")], RULES, TODAY)
    assert plan.order == ["passport"]


def test_insurance_expiring_before_visa_renewal_goes_first() -> None:
    plan = build_plan(
        [
            doc(DocType.RESIDENCE_VISA, "2027-01-15"),
            doc(DocType.HEALTH_INSURANCE, "2027-01-05"),
            doc(DocType.PASSPORT, "2030-05-01"),
        ],
        RULES,
        TODAY,
    )
    assert plan.order == ["health_insurance", "residence_visa"]


def test_missing_dependency_becomes_a_question_not_a_guess() -> None:
    plan = build_plan([doc(DocType.RESIDENCE_VISA, "2027-01-15")], RULES, TODAY)
    assert plan.order == ["residence_visa"]
    assert {q.missing for q in plan.questions} == {DocType.PASSPORT, DocType.HEALTH_INSURANCE}


def test_nothing_due_gives_empty_plan() -> None:
    plan = build_plan([doc(DocType.EMIRATES_ID, "2028-01-01")], RULES, TODAY)
    assert plan.steps == [] and plan.questions == []


def test_overdue_is_flagged_and_starts_today() -> None:
    plan = build_plan([doc(DocType.HEALTH_INSURANCE, "2026-11-20")], RULES, TODAY)
    step = plan.steps[0]
    assert step.overdue and step.start_by == TODAY


def test_family_members_are_planned_separately() -> None:
    plan = build_plan(
        [
            doc(DocType.HEALTH_INSURANCE, "2026-12-20", person="child"),
            doc(DocType.HEALTH_INSURANCE, "2027-06-30"),
        ],
        RULES,
        TODAY,
    )
    assert [(s.person_id, s.doc_type) for s in plan.steps] == [("child", DocType.HEALTH_INSURANCE)]


def test_emirate_rule_applies_only_in_that_emirate() -> None:
    # Tenancy's 90-day window opens first, but in Dubai Ejari needs a valid Emirates ID.
    docs = [
        doc(DocType.TENANCY_CONTRACT, "2027-01-30"),
        doc(DocType.EMIRATES_ID, "2027-01-20"),
        doc(DocType.RESIDENCE_VISA, "2028-01-01"),
    ]
    dubai = build_plan(docs, RULES, TODAY, emirate="DXB")
    assert dubai.order == ["emirates_id", "tenancy_contract"]
    assert dubai.steps[1].after == [DocType.EMIRATES_ID]
    # No tenancy rule outside Dubai yet: default 30-day window and no dependency.
    elsewhere = build_plan(docs, RULES, TODAY, emirate="SHJ")
    tenancy = next(s for s in elsewhere.steps if s.doc_type == DocType.TENANCY_CONTRACT)
    assert tenancy.after == []


def test_dependency_still_valid_is_not_pulled_in() -> None:
    plan = build_plan(
        [doc(DocType.TENANCY_CONTRACT, "2027-01-30"), doc(DocType.EMIRATES_ID, "2027-06-10")],
        RULES,
        TODAY,
        emirate="DXB",
    )
    assert plan.order == ["tenancy_contract"]


def test_unverified_rules_are_marked_simulated() -> None:
    unverified = [Rule(doc_type=DocType.HEALTH_INSURANCE, renew_window_days=30)]
    plan = build_plan([doc(DocType.HEALTH_INSURANCE, "2026-12-20")], unverified, TODAY)
    assert plan.steps[0].simulated


def test_verified_seed_rules_are_not_simulated() -> None:
    plan = build_plan([doc(DocType.HEALTH_INSURANCE, "2026-12-20")], RULES, TODAY)
    assert not plan.steps[0].simulated


def test_rule_cycle_is_an_error() -> None:
    cyclic = [
        Rule(doc_type=DocType.PASSPORT, depends_on=[DocType.EMIRATES_ID], renew_window_days=30),
        Rule(doc_type=DocType.EMIRATES_ID, depends_on=[DocType.PASSPORT], renew_window_days=30),
    ]
    with pytest.raises(RuleCycleError):
        build_plan(
            [doc(DocType.PASSPORT, "2026-12-20"), doc(DocType.EMIRATES_ID, "2026-12-25")],
            cyclic,
            TODAY,
        )


def test_reader_asks_for_low_confidence_or_missing_dates() -> None:
    out = ReaderOutput(
        doc_type=DocType.EMIRATES_ID,
        doc_type_confidence=0.97,
        language=["ar", "en"],
        fields={
            "issue_date": FieldReading(value="2024-01-20", confidence=0.95),
            "expiry_date": FieldReading(value="2027-01-20", confidence=0.62),
        },
    )
    assert out.low_confidence_fields() == ["expiry_date"]
    out.fields.pop("issue_date")
    assert out.low_confidence_fields() == ["issue_date", "expiry_date"]
