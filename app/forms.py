"""Form prefill packs (E-012): what each official renewal form asks for, ready to copy.

Daftar never fills in or submits a government form, and never logs in to UAE Pass: the user
does that on the official service. This pack puts the answers in one place, copied from the
user's own confirmed documents, with a link to the official service page and, where a step
needs a phone call (the insurer, the landlord), a short script to read from.

Links: only official pages. A link marked verified is one whose page was checked (D-024,
docs/research/rules-evidence.md, the same URLs as rules.source_url). The GDRFA home page is
the official Dubai residence authority; its sub-service pages are not yet checked, so the
pack says so instead of guessing a deep link.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agents.schemas import DocType

ICP_RESIDENCE = "https://icp.gov.ae/en/services-details?serviceid=64afe3c1035448005bd52e66"
ICP_EMIRATES_ID = "https://icp.gov.ae/en/services-details?serviceid=64afe3c1035448005bd52e5d"
GDRFA = "https://www.gdrfad.gov.ae"
DLD_EJARI = "https://dubailand.gov.ae/en/eservices/register-renew-tenancy-contract/"


@dataclass(frozen=True)
class Link:
    label: str
    url: str
    verified: bool


@dataclass(frozen=True)
class Ask:
    """One answer the form asks for, and where in the user's documents it comes from."""

    label: str
    doc_type: DocType
    field: str  # a key of documents.fields, or issue_date / expiry_date


@dataclass(frozen=True)
class Pack:
    service: str
    links: list[Link]
    asks: list[Ask]
    have_ready: list[str]
    call_script: str | None = None
    notes: list[str] = field(default_factory=list)


P, V, E, I, T = (  # noqa: E741
    DocType.PASSPORT,
    DocType.RESIDENCE_VISA,
    DocType.EMIRATES_ID,
    DocType.HEALTH_INSURANCE,
    DocType.TENANCY_CONTRACT,
)

PACKS: dict[DocType, Pack] = {
    V: Pack(
        service="Renew a residence visa",
        links=[
            Link("ICP: renew residence (all emirates but Dubai)", ICP_RESIDENCE, True),
            Link("GDRFA Dubai (residence in Dubai)", GDRFA, False),
        ],
        asks=[
            Ask("Full name (as in passport)", P, "name_en"),
            Ask("Nationality", P, "nationality"),
            Ask("Passport number", P, "passport_number"),
            Ask("Passport expiry date", P, "expiry_date"),
            Ask("Emirates ID number", E, "id_number"),
            Ask("Residence file number", V, "file_number"),
            Ask("Sponsor", V, "sponsor"),
            Ask("Profession", V, "profession"),
            Ask("Current visa expiry date", V, "expiry_date"),
            Ask("Health insurance policy number", I, "policy_number"),
            Ask("Insurer", I, "insurer"),
        ],
        have_ready=[
            "Passport, valid for at least 6 more months",
            "Valid health insurance",
            "Medical fitness result (most categories)",
            "A recent passport-size photo",
        ],
        call_script=(
            "Hello, I'm {name}. My residence visa expires on {expiry}. Could you start the "
            "renewal with ICP / GDRFA, or tell me what you need from me? My file number is "
            "{file_number}."
        ),
        notes=[
            "Your employer or sponsor usually applies; this call script is for HR.",
            "In Dubai, residence is handled by GDRFA. Its service pages are not yet checked by "
            "Daftar, so start from the GDRFA home page.",
        ],
    ),
    E: Pack(
        service="Renew an Emirates ID",
        links=[Link("ICP: renew Emirates ID", ICP_EMIRATES_ID, True)],
        asks=[
            Ask("Emirates ID number", E, "id_number"),
            Ask("Full name (English)", E, "name_en"),
            Ask("Full name (Arabic)", E, "name_ar"),
            Ask("Nationality", E, "nationality"),
            Ask("Emirates ID expiry date", E, "expiry_date"),
            Ask("Passport number", P, "passport_number"),
            Ask("Residence file number", V, "file_number"),
        ],
        have_ready=[
            "Valid residence visa (the ID is renewed with it)",
            "Passport",
            "A recent passport-size photo; biometrics if ICP asks",
        ],
        notes=["Outside Dubai, the ID renewal is submitted with the residence application."],
    ),
    T: Pack(
        service="Renew a tenancy contract (Ejari)",
        links=[Link("DLD: register or renew a tenancy contract (Ejari)", DLD_EJARI, True)],
        asks=[
            Ask("Contract number", T, "contract_number"),
            Ask("Tenant name", T, "tenant_name"),
            Ask("Landlord", T, "landlord_name"),
            Ask("Property", T, "property"),
            Ask("Annual rent (AED)", T, "annual_rent_aed"),
            Ask("Contract end date", T, "expiry_date"),
            Ask("Emirates ID number", E, "id_number"),
        ],
        have_ready=["Emirates ID", "Signed renewed contract", "Title deed number from landlord"],
        call_script=(
            "Hello, this is {name}, your tenant at {property}. The contract ends on {expiry}. "
            "I'd like to renew. Could you send the renewed contract so I can register it in Ejari?"
        ),
    ),
    I: Pack(
        service="Renew health insurance",
        links=[],
        asks=[
            Ask("Policy number", I, "policy_number"),
            Ask("Member name", I, "member_name"),
            Ask("Insurer", I, "insurer"),
            Ask("Policy end date", I, "expiry_date"),
            Ask("Emirates ID number", E, "id_number"),
        ],
        have_ready=["Emirates ID", "Policy number"],
        call_script=(
            "Hello, I'm {name}. My policy {policy_number} ends on {expiry}. I'd like to renew it "
            "so that it stays valid through my visa renewal. What do you need from me?"
        ),
        notes=["Renew with your insurer or your employer's HR; there is no government form."],
    ),
    P: Pack(
        service="Renew a passport",
        links=[],
        asks=[
            Ask("Passport number", P, "passport_number"),
            Ask("Full name", P, "name_en"),
            Ask("Nationality", P, "nationality"),
            Ask("Passport expiry date", P, "expiry_date"),
            Ask("Emirates ID number", E, "id_number"),
        ],
        have_ready=["Current passport", "Emirates ID and residence visa", "Passport photos"],
        call_script=(
            "Hello, I'm a {nationality} citizen living in the UAE. My passport {passport_number} "
            "expires on {expiry}. How do I book a renewal appointment?"
        ),
        notes=["Passports are renewed by your country's embassy or consulate in the UAE."],
    ),
}


def _value(docs: dict[str, dict], doc_type: DocType, name: str) -> str | None:
    doc = docs.get(doc_type.value)
    if not doc:
        return None
    raw = doc.get(name) if name in ("issue_date", "expiry_date") else doc["fields"].get(name)
    if isinstance(raw, dict):  # {"value": ...} as some readers stored it
        raw = raw.get("value")
    text = (raw.isoformat() if hasattr(raw, "isoformat") else str(raw or "")).strip()
    return text or None


def build(doc_type: DocType, person_docs: list[dict], person_name: str) -> dict[str, Any] | None:
    """The pack for one renewal, filled from one person's confirmed documents (latest of each
    type). None for a type with no pack (other)."""
    pack = PACKS.get(doc_type)
    if pack is None:
        return None
    latest: dict[str, dict] = {}
    for d in person_docs:
        cur = latest.get(d["type"])
        if cur is None or (d.get("expiry_date") or "") > (cur.get("expiry_date") or ""):
            latest[d["type"]] = d
    fields = [
        {
            "label": a.label,
            "value": _value(latest, a.doc_type, a.field),
            "from": a.doc_type.value,
        }
        for a in pack.asks
    ]
    script = None
    if pack.call_script:
        fill = {
            "name": person_name,
            "expiry": _value(latest, doc_type, "expiry_date") or "[date]",
            "file_number": _value(latest, V, "file_number") or "[file number]",
            "property": _value(latest, T, "property") or "[property]",
            "policy_number": _value(latest, I, "policy_number") or "[policy number]",
            "passport_number": _value(latest, P, "passport_number") or "[passport number]",
            "nationality": _value(latest, P, "nationality") or "[nationality]",
        }
        script = pack.call_script.format(**fill)
    return {
        "service": pack.service,
        "links": [{"label": x.label, "url": x.url, "verified": x.verified} for x in pack.links],
        "fields": fields,
        "have_ready": pack.have_ready,
        "call_script": script,
        "notes": pack.notes,
        "never": "Daftar never fills in or submits the form and never asks for your UAE Pass.",
    }
