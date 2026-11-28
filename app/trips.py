"""Trip check (E-014): before travel, will your documents still work while you're away?

Checked in code from the user's confirmed documents, for each person travelling:
- residence visa valid until the return date (else: renew before you go);
- passport valid 6 months past the return date (ICP requires 6 months for a residence
  renewal; many countries ask the same for entry);
- Emirates ID and health insurance valid until the return date;
- time outside: more than 180 days in a row and the residence visa lapses (u.ae general
  provisions; Golden visa holders are exempt). ICP's permit to stay outside longer is
  applied for from abroad, and not for Dubai residence.
Every rule carries its official source. Daftar does not book or apply for anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

Level = Literal["stop", "warn", "ok"]

U_AE_RESIDENCE = (
    "https://u.ae/en/information-and-services/visa-and-emirates-id/Visa-information/"
    "general-provisions-for-the-residence-visa"
)
ICP_STAY_OUTSIDE = "https://icp.gov.ae/en/services-details/?serviceid=68e352d65ae59b00117383fc"
ICP_RESIDENCE = "https://icp.gov.ae/en/services-details?serviceid=64afe3c1035448005bd52e66"
MAX_DAYS_OUTSIDE = 180
PASSPORT_MARGIN_DAYS = 180


@dataclass(frozen=True)
class Finding:
    person: str
    level: Level
    text: str
    source: str | None = None


def check(
    people: dict[str, str],
    docs: list[dict],
    depart: date,
    back: date,
    today: date,
) -> list[Finding]:
    """`people`: id -> name of who travels. `docs`: their confirmed documents
    (person_id, type, expiry_date). Most serious first."""
    out: list[Finding] = []
    days = (back - depart).days
    latest: dict[tuple[str, str], date] = {}
    for d in docs:
        if d.get("expiry_date") is None or d["person_id"] not in people:
            continue
        key = (d["person_id"], d["type"])
        latest[key] = max(latest.get(key, d["expiry_date"]), d["expiry_date"])

    def fmt(d: date) -> str:
        return f"{d.day} {d:%b %Y}"

    def when(exp: date) -> str:
        """Already expired, expires before leaving, or during the trip: said as such."""
        if exp < today:
            return f"expired on {fmt(exp)}"
        if exp < depart:
            return f"expires on {fmt(exp)}, before you leave"
        return f"expires on {fmt(exp)}, while you are away"

    for pid, name in people.items():
        visa = latest.get((pid, "residence_visa"))
        if visa is None:
            out.append(Finding(name, "warn", "No residence visa in Daftar: add it to check it."))
        elif visa < back:
            when = "has already expired" if visa < today else f"expires on {fmt(visa)}"
            out.append(Finding(
                name, "stop",
                f"Residence visa {when}, before you are back ({fmt(back)}). Renew it before you "
                "travel, or you may not be able to return as a resident.",
                ICP_RESIDENCE,
            ))  # fmt: skip
        else:
            out.append(Finding(name, "ok", f"Residence visa valid until {fmt(visa)}."))

        passport = latest.get((pid, "passport"))
        if passport is None:
            out.append(Finding(name, "warn", "No passport in Daftar: add it to check it."))
        elif passport < back:
            out.append(Finding(
                name, "stop", f"Passport {when(passport)}.",
                ICP_RESIDENCE,
            ))  # fmt: skip
        elif passport < back + timedelta(days=PASSPORT_MARGIN_DAYS):
            out.append(Finding(
                name, "warn",
                f"Passport expires on {fmt(passport)}, less than 6 months after you are back. "
                "Many countries refuse entry with under 6 months left, and ICP needs 6 months "
                "to renew a residence.",
                ICP_RESIDENCE,
            ))  # fmt: skip
        else:
            out.append(Finding(name, "ok", f"Passport valid until {fmt(passport)}."))

        for t, label in (("emirates_id", "Emirates ID"), ("health_insurance", "Health insurance")):
            exp = latest.get((pid, t))
            if exp is not None and exp < back:
                out.append(Finding(
                    name, "warn", f"{label} {when(exp)}. Renew it before you travel."
                ))  # fmt: skip

    if days > MAX_DAYS_OUTSIDE:
        out.insert(0, Finding(
            "Everyone travelling", "stop",
            f"{days} days outside the UAE. After more than {MAX_DAYS_OUTSIDE} days in a row a "
            "residence visa lapses (Golden visa holders excepted). Outside Dubai, ICP can issue "
            "a permit to stay longer, applied for from abroad.",
            U_AE_RESIDENCE,
        ))  # fmt: skip
    elif days > MAX_DAYS_OUTSIDE - 30:
        out.insert(0, Finding(
            "Everyone travelling", "warn",
            f"{days} days outside the UAE: close to the {MAX_DAYS_OUTSIDE}-day limit after which "
            "a residence visa lapses.",
            U_AE_RESIDENCE,
        ))  # fmt: skip
    rank = {"stop": 0, "warn": 1, "ok": 2}
    return sorted(out, key=lambda f: rank[f.level])
