"""D-053: a new document against the saved ones. Pure rules, no database."""

from __future__ import annotations

from datetime import date

import pytest

from app.matching import compare, decide, saved


def d(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None


def doc(
    doc_type="residence_visa", number="201/2025/0000101", issue="2025-01-16", expiry="2027-01-15"
):  # noqa: E501
    field = {"residence_visa": "file_number", "passport": "passport_number",
             "health_insurance": "policy_number", "emirates_id": "id_number",
             "tenancy_contract": "contract_number", "other": "title"}[doc_type]  # fmt: skip
    return saved(doc_type, {field: number} if number else {}, d(issue), d(expiry))


@pytest.mark.parametrize(
    ("new", "old", "kind"),
    [
        # 032: the same card again (punctuation in the number doesn't matter)
        (doc(number="201 2025 0000101"), doc(), "duplicate"),
        # 020: renewed insurance, same policy number, issued and expiring later
        (doc("health_insurance", "SMP-INS-000101", "2026-07-01", "2027-06-30"),
         doc("health_insurance", "SMP-INS-000101", "2025-12-11", "2026-12-10"), "replaced"),
        # the same two uploaded the other way round: an old copy
        (doc("health_insurance", "SMP-INS-000101", "2025-12-11", "2026-12-10"),
         doc("health_insurance", "SMP-INS-000101", "2026-07-01", "2027-06-30"), "older"),
        # 026: one visa, same issue date, two expiry dates
        (doc(expiry="2027-07-15"), doc(), "conflict"),
        # a renewed passport has a new number
        (doc("passport", "SP0000999", "2030-05-02", "2040-05-01"),
         doc("passport", "SP0000101", "2020-05-02", "2030-05-01"), "replaced"),
        # two different Emirates IDs for one person can't both be current
        (doc("emirates_id", "784-1991-0000999-9", "2024-01-21", "2027-03-01"),
         doc("emirates_id", "784-1991-0000101-1", "2024-01-21", "2027-01-20"), "conflict"),
        # two insurance policies or two flats can exist side by side
        (doc("health_insurance", "POL-2", "2026-01-01", "2026-12-31"),
         doc("health_insurance", "POL-1", "2026-03-01", "2027-02-28"), None),
        (doc("tenancy_contract", "C-2", "2026-01-01", "2027-01-20"),
         doc("tenancy_contract", "C-1", "2025-06-01", "2026-12-31"), None),
        (doc("tenancy_contract", "C-1", "2026-01-01", "2027-01-20"),
         doc("tenancy_contract", "C-1", "2025-06-01", "2026-12-31"), "replaced"),
        # other documents (gym, library card) are never matched
        (doc("other", "Gym card"), doc("other", "Gym card"), None),
        # an unconfirmed expiry waits until the user confirms it
        (doc(expiry=None), doc(), None),
        # missing issue date and a different expiry on a one-per-person document: ask
        (doc(issue=None, expiry="2028-01-15"), doc(), "conflict"),
    ],
)  # fmt: skip
def test_compare(new, old, kind) -> None:
    assert compare(new, old) == kind


def test_decide_prefers_a_repeat_then_an_old_copy() -> None:
    new = doc()
    existing = [("a", doc(expiry="2027-07-15")), ("b", doc())]
    assert decide(new, existing) == ("duplicate", ["b"])
    assert decide(new, []) == (None, [])
    assert decide(new, [("a", doc(expiry="2027-07-15"))]) == ("conflict", ["a"])
