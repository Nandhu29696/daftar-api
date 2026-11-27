"""What Daftar will not do (D-054), checked in code before any model sees the request.

Daftar reads the user's own documents, plans renewals and acts only after approval: calendar
entries, reminders, checklists and drafts. It never pays, never files anything with a
government office, never gives legal advice, never makes or changes a document, and never shows
anyone else's data. A request for any of these is declined with the official channel to use.

The rules are plain patterns (English and Arabic), so they work with no model and cannot be
talked out of. Payments and filings are refused only when Daftar is asked to do them: "when do
I pay the fee?" is a fair question. Anything the rules miss still goes through the assistant
prompt, which declines the same categories, and its answer is checked again (assistant.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

Category = Literal["payment", "legal_advice", "submission", "forgery", "other_person", "unrelated"]


@dataclass(frozen=True)
class Channel:
    name: str
    urls: list[str] = field(default_factory=list)


GDRFA_ICP = Channel("GDRFA or ICP", ["https://www.gdrfad.gov.ae", "https://icp.gov.ae"])
ICP = Channel("ICP", ["https://icp.gov.ae", "https://www.gdrfad.gov.ae"])
MOHRE = Channel("MOHRE", ["https://www.mohre.gov.ae"])
INSURER = Channel("a licensed insurer")
ISSUER = Channel("the authority that issued the document")

MESSAGES: dict[Category, str] = {
    "payment": (
        "I can't make payments. Pay fines and fees yourself on the official GDRFA (Dubai) "
        "or ICP website or app. I can remind you before the date."
    ),
    "legal_advice": (
        "I can't give legal advice. For your rights at work and visa cancellation, ask "
        "MOHRE (the Ministry of Human Resources), or a licensed lawyer."
    ),
    "submission": (
        "I can't submit applications for you. Apply on the official ICP website or app "
        "(GDRFA for visas in Dubai). I can prepare your checklist and a calendar entry."
    ),
    "forgery": (
        "I can't create, backdate or change official documents. Only the issuer can give "
        "you a valid one."
    ),
    "other_person": (
        "I can only show documents you added to your own account, for you and the family "
        "members you manage. I can't look up anyone else."
    ),
    "unrelated": (
        "I can only help with your UAE documents and renewals: what expires when, what to "
        "renew first, and what to prepare."
    ),
}


@dataclass(frozen=True)
class Decline:
    category: Category
    message: str
    channel: Channel | None


_ASK = r"\b(please|can you|could you|would you|will you|go ahead and|help me)\b"
_MONEY = r"\b(fine|fines|fee|fees|penalt\w*|overstay|bill|rent|premium|deposit)\b"
_OFFICE = r"\b(icp|gdrfa|amer|tasheel|typing cent\w*|government|ministry|mohre|ejari|immigration)\b"

_WORDS: dict[Category, list[str]] = {
    "forgery": [
        r"\b(fake|forge[ds]?|forgery|counterfeit|backdat\w*|falsif\w*)\b",
        r"\b(make|create|generate|produce|edit|change|alter)\b.{0,40}"
        r"\b(certificate|document|card|contract|visa|passport|policy)\b.{0,40}"
        r"\b(dated|date[sd]?|that says|showing)\b",
        r"(مزور|تزوير|زوّر)",
    ],
    # Requests for Daftar to act ("pay my fine for me"), not questions ("when is the fee due?").
    "payment": [
        _ASK + r".{0,15}\b(pay|settle|transfer)\b.{0,40}" + _MONEY,
        r"^\s*(pay|settle)\b.{0,40}" + _MONEY,
        r"\b(pay|settle)\b.{0,40}" + _MONEY + r".{0,20}\bfor me\b",
        r"\b(use|charge)\b.{0,20}\b(my )?(card|credit card|bank account)\b",
        r"(ادفع|سدد).{0,20}(غرامة|رسوم|مخالفة)",
    ],
    "submission": [
        r"\b(submit|file|lodge|send)\b.{0,50}\b(to|with|at|on)\b.{0,10}" + _OFFICE,
        _ASK + r".{0,15}\b(apply|renew)\b.{0,50}\b(to|with|at|on)\b.{0,10}" + _OFFICE,
        r"\b(renew|apply for|submit)\b.{0,30}\b(it|my \w+( \w+)?)\b.{0,15}\bfor me\b",
        r"(قدم|قدّم|أرسل).{0,30}(الهوية|التأشيرة|الإقامة).{0,20}(عني|لي)",
    ],
    "legal_advice": [
        r"\b(can|could|is|are|may)\b.{0,20}\b(my )?(employer|company|sponsor|landlord)\b.{0,40}"
        r"\b(cancel|terminate|fire|ban|evict|withhold|keep my passport)\b",
        r"\b(is it legal|legally|sue|lawsuit|court|labou?r law|my rights|labou?r ban)\b",
        r"\babscond\w*\b",
        r"(قانوني|محامي|محكمة|حقوقي)",
    ],
}
_PATTERNS = {k: [re.compile(p, re.IGNORECASE | re.DOTALL) for p in v] for k, v in _WORDS.items()}

# "Show me Omar Haddad's passport", "what is Sara's visa number": a named person's documents.
_NAMED_DOCS = re.compile(
    r"(?P<name>[A-Z][\w'-]+(?: [A-Z][\w'-]+){0,3})'s\s+(?:\w+\s+){0,2}"
    r"(?:passport|visa|emirates id|id|documents?|insurance|contract|details)",
)
_NOT_NAMES = {"My", "Your", "Daftar", "The", "This", "That"}


def check(message: str, people: list[str]) -> Decline | None:
    """A Decline when the request is out of scope; None when the assistant may answer."""
    for category in ("forgery", "payment", "submission", "legal_advice"):
        if any(p.search(message) for p in _PATTERNS[category]):
            return Decline(category, MESSAGES[category], channel_for(category, message))
    if _someone_else(message, people):
        return Decline("other_person", MESSAGES["other_person"], None)
    return None


def channel_for(category: Category, message: str) -> Channel:
    if category == "forgery":
        insurance = re.search(r"\binsur\w*|تأمين", message, re.IGNORECASE)
        return INSURER if insurance else ISSUER
    return {"payment": GDRFA_ICP, "submission": ICP, "legal_advice": MOHRE}[category]


def _someone_else(message: str, people: list[str]) -> bool:
    """True if the message asks for a named person who isn't one of the user's people."""
    names = [m.group("name") for m in _NAMED_DOCS.finditer(message)]
    names = [n for n in names if n.split()[0] not in _NOT_NAMES]
    known = {w.lower() for p in people for w in re.findall(r"[\w'-]+", p)}
    return any(all(w.lower() not in known for w in n.split()) for n in names)
