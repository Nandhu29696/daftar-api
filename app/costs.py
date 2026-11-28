"""Renewal cost estimate (E-015): official government fees for what is due soon.

A fee is shown only with the official page it comes from; anything else is "[To validate]",
never a guess. Fees checked on 28 Nov 2026:

- ICP "Identity Card Renewal": AED 100 per year of residence + AED 100 smart application fee.
- ICP "Renewal of residency permits": AED 100 per year + AED 100 application + AED 100 smart
  service fee. These are ICP's fees (all emirates but Dubai); GDRFA (Dubai) lists its own.
- u.ae: renewing an Emirates ID late costs AED 20 a day, up to AED 1,000.

Not included: medical fitness, insurance premiums, typing-centre or courier charges, and fees
set by an embassy, landlord or insurer. The estimate says so.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta

ICP_EID = "https://icp.gov.ae/en/services-details/?serviceid=64afe3c1035448005bd52e5d"
ICP_RESIDENCE = "https://icp.gov.ae/en/services-details/?serviceid=64afe3c1035448005bd52e66"
U_AE_EID = "https://u.ae/en/information-and-services/visa-and-emirates-id/emirates-id"

LABELS = {
    "residence_visa": "Residence visa",
    "emirates_id": "Emirates ID",
    "passport": "Passport",
    "health_insurance": "Health insurance",
    "tenancy_contract": "Tenancy contract (Ejari)",
}
NOT_GOVERNMENT = {
    "passport": "Set by your country's embassy.",
    "health_insurance": "Set by your insurer or employer.",
    "tenancy_contract": "Ejari registration and rent are set by DLD and your landlord.",
}


@dataclass(frozen=True)
class Item:
    person: str
    document: str
    due: str
    amount_aed: int | None  # None = [To validate]
    detail: str
    source: str | None


def _years(issue: date | None, expiry: date) -> int:
    """Renewed for as long as the current one ran (1 to 3 years); 2 when unknown."""
    if issue is None:
        return 2
    return max(1, min(3, round((expiry - issue).days / 365)))


def estimate(
    docs: list[dict], people: dict[str, str], today: date, days: int, emirate: str
) -> dict:
    """`docs`: confirmed documents (person_id, type, issue_date, expiry_date)."""
    horizon = today + timedelta(days=days)
    items: list[Item] = []
    for d in sorted(docs, key=lambda d: d["expiry_date"]):
        if d["expiry_date"] is None or d["expiry_date"] > horizon or d["type"] not in LABELS:
            continue
        who, t, exp = people.get(d["person_id"], ""), d["type"], d["expiry_date"]
        years = _years(d.get("issue_date"), exp)
        label = LABELS[t]
        if t == "emirates_id":
            late = ""
            if exp < today:
                fine = min(1000, 20 * max(0, (today - exp).days - 30))
                late = f" Late now: AED 20 a day after the 30-day grace, up to 1,000 (AED {fine} so far)."  # noqa: E501
            items.append(Item(
                who, label, exp.isoformat(), 100 * years + 100,
                f"AED 100 x {years} year(s) + AED 100 smart application fee.{late}", ICP_EID,
            ))  # fmt: skip
        elif t == "residence_visa" and emirate != "DXB":
            items.append(Item(
                who, label, exp.isoformat(), 100 * years + 200,
                f"AED 100 x {years} year(s) + AED 100 application + AED 100 smart service.",
                ICP_RESIDENCE,
            ))  # fmt: skip
        elif t == "residence_visa":
            items.append(Item(
                who, label, exp.isoformat(), None,
                "[To validate] Dubai residence is renewed through GDRFA, which sets its own fees.",
                None,
            ))  # fmt: skip
        else:
            items.append(Item(
                who, label, exp.isoformat(), None, f"[To validate] {NOT_GOVERNMENT[t]}", None
            ))  # fmt: skip
    known = [i.amount_aed for i in items if i.amount_aed is not None]
    return {
        "days": days,
        "total_aed": sum(known),
        "to_validate": sum(1 for i in items if i.amount_aed is None),
        "items": [asdict(i) for i in items],
        "excludes": "Official government fees only. Not included: medical fitness, insurance "
        "premiums, typing-centre and courier charges. Check the official page before paying.",
    }
