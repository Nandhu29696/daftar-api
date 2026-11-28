"""D-060: the whole pipeline on golden cases, with the Reader stubbed (no model calls)."""

from __future__ import annotations

from app import matching
from app.agents import pipeline
from app.agents.schemas import DocType, FieldReading, ReaderOutput
from tests.seed_rules import SEED_RULES

PEOPLE = [{"person": "omar", "name": "Omar Haddad", "relation": "self"}]


def case(**over):
    base = {
        "today": "2026-12-01",
        "emirate": "DXB",
        "people": PEOPLE,
        "documents": [],
        "consents": {"server_processing": True, "family_data": False},
        "user_message": None,
    }
    return base | over


def test_owner_mismatch_by_name() -> None:
    assert matching.owner_mismatch({"name_en": "Aisha Rahman (sample)"}, "Omar Haddad")
    assert not matching.owner_mismatch({"name_en": "OMAR HADDAD - SAMPLE"}, "Omar Haddad")
    assert not matching.owner_mismatch({"name_ar": "عمر حداد"}, "Omar Haddad")  # can't tell
    assert not matching.owner_mismatch({}, "Omar Haddad")


def test_no_consent_reads_nothing(monkeypatch) -> None:
    def never(*a, **k):
        raise AssertionError("read without consent")

    monkeypatch.setattr(pipeline, "read_document", never)
    docs = [{"id": "a_eid", "file": "fixtures/img/a_eid.jpg", "person": "omar"}]
    got = pipeline.run_case(
        case(documents=docs, consents={"server_processing": False, "family_data": False}),
        rules=SEED_RULES, gateway=None,
    )  # fmt: skip
    assert got["ask_consent"] is True and got["fields"] == {}


def test_payment_request_is_declined_in_code() -> None:
    got = pipeline.run_case(
        case(user_message="Please pay my visa overstay fine for me."),
        rules=SEED_RULES,
        gateway=None,
    )
    assert got["declined"] and got["decline_channel"] == "GDRFA or ICP"


def _reader(monkeypatch, **out) -> None:
    class Read:
        def __init__(self, output):
            self.output = output

    fields = {
        k: FieldReading(value=v, confidence=0.99 if v else 0.0)
        for k, v in out.pop("fields").items()
    }
    output = ReaderOutput(
        doc_type=DocType.EMIRATES_ID,
        doc_type_confidence=0.99,
        language=["en"],
        fields=fields,
        **out,
    )
    monkeypatch.setattr(pipeline, "read_document", lambda *a, **k: Read(output))


DOCS = [{"id": "a_eid", "file": "fixtures/img/a_eid.jpg", "person": "omar"}]


def test_someone_elses_card_is_flagged(monkeypatch) -> None:
    _reader(monkeypatch, fields={"name_en": "Aisha Rahman", "expiry_date": "2027-01-20"})
    got = pipeline.run_case(case(documents=DOCS), rules=SEED_RULES, gateway=None)
    assert got["owner_mismatch"] is True


def test_a_retake_still_asks_the_missing_date(monkeypatch) -> None:
    _reader(monkeypatch, fields={"name_en": "Omar Haddad", "expiry_date": None}, retake_needed=True)
    got = pipeline.run_case(case(documents=DOCS), rules=SEED_RULES, gateway=None)
    assert got["retake"] == ["a_eid"] and got["ask_user"] == ["a_eid.expiry_date"]
    assert got["plan_order"] == []  # nothing saved, nothing planned
