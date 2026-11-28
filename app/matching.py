"""D-053: a new document against the person's saved documents of the same type.

A person has one current Emirates ID, residence visa and passport; a second one is either the
same card again, a renewal, an old copy, or a disagreement the user must settle. Insurance
policies and tenancy contracts can exist side by side, so for those only the same document
(same number, or no number to tell them apart) is matched; `other` documents never are.

    duplicate  same document again (same expiry, no different number): nothing new is saved
    replaced   issued later and expiring later: the old one is archived, leaves the plan
    older      issued earlier and expiring earlier: the new one is kept only as archived
    conflict   none of the above (e.g. same issue date, different expiry): both are flagged,
               leave the plan, and the user picks the right one

Dates decide; document numbers only tell two different documents apart (a renewed passport
has a new number, a renewed Emirates ID keeps its number).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

Kind = Literal["duplicate", "replaced", "older", "conflict"]

# The field that names one document. A type not listed here (other) is never matched.
NUMBER_FIELD = {
    "emirates_id": "id_number",
    "residence_visa": "file_number",
    "passport": "passport_number",
    "health_insurance": "policy_number",
    "tenancy_contract": "contract_number",
    "vehicle_registration": "plate_number",
    "driving_licence": "licence_number",
}
# One current document per person: two that disagree must be settled.
ONE_PER_PERSON = {"emirates_id", "residence_visa", "passport"}

MESSAGES: dict[Kind, str] = {
    "duplicate": "You already saved this document, so nothing new was added.",
    "replaced": "This replaces your older one, which is now archived and out of the plan.",
    "older": "You already have a newer one, so this was saved as an old copy.",
    "conflict": (
        "This disagrees with one you saved before. Check both and keep the right one; "
        "neither is in the plan until you do."
    ),
}


@dataclass(frozen=True)
class Saved:
    type: str
    number: str | None
    issue_date: date | None
    expiry_date: date | None


def _number(value: object) -> str | None:
    text = re.sub(r"[^0-9A-Za-z]", "", str(value or "")).upper()
    return text or None


def saved(doc_type: str, fields: dict, issue: date | None, expiry: date | None) -> Saved:
    field = NUMBER_FIELD.get(doc_type)
    return Saved(doc_type, _number(fields.get(field)) if field else None, issue, expiry)


def compare(new: Saved, old: Saved) -> Kind | None:
    """How `new` relates to `old` (same person). None: they are separate documents."""
    if new.type != old.type or new.type not in NUMBER_FIELD:
        return None
    if new.expiry_date is None or old.expiry_date is None:
        return None  # an unconfirmed expiry is compared again once the user confirms it
    different = new.number is not None and old.number is not None and new.number != old.number
    if different and new.type not in ONE_PER_PERSON:
        return None  # a second policy or a second flat
    if new.expiry_date == old.expiry_date:
        return None if different else "duplicate"
    if new.issue_date and old.issue_date:
        if new.expiry_date > old.expiry_date and new.issue_date > old.issue_date:
            return "replaced"
        if new.expiry_date < old.expiry_date and new.issue_date < old.issue_date:
            return "older"
    return "conflict"


def decide(new: Saved, existing: list[tuple[str, Saved]]) -> tuple[Kind | None, list[str]]:
    """The outcome for `new` against every saved document, and the ids it applies to.

    A repeat wins (nothing is saved), then an old copy (nothing else changes), then a
    conflict, then a renewal.
    """
    found: dict[Kind, list[str]] = {}
    for doc_id, old in existing:
        if kind := compare(new, old):
            found.setdefault(kind, []).append(doc_id)
    for kind in ("duplicate", "older", "conflict", "replaced"):
        if kind in found:
            return kind, found[kind]
    return None, []


# --- Whose document is it? (golden case 030) ------------------------------------------------

_NAME_FIELDS = ("name_en", "member_name", "tenant_name")
_SAMPLE = re.compile(r"\(sample\)|-\s*sample\b", re.IGNORECASE)


def _name_parts(name: str) -> set[str]:
    clean = _SAMPLE.sub(" ", name)
    return {p for p in re.findall(r"[A-Za-z]+", clean.lower()) if len(p) >= 3}


def owner_mismatch(fields: dict, person_name: str) -> bool:
    """True when the English name read from the document shares no name with the person it is
    being added to: probably someone else's document. Unknown (no English name read, or only
    Arabic) is never a mismatch; the user is asked, nothing is blocked."""
    for key in _NAME_FIELDS:
        raw = fields.get(key)
        if isinstance(raw, dict):
            raw = raw.get("value")
        read = _name_parts(str(raw or ""))
        if read:
            return not (read & _name_parts(person_name))
    return False
