"""E-012: form packs, filled from the person's own confirmed documents. Never submitted."""

from __future__ import annotations

from datetime import date

from app.agents.schemas import DocType
from app.forms import PACKS, build
from tests.test_api import EID, self_person


def doc(t, fields, expiry="2027-01-15"):
    expires = date.fromisoformat(expiry)
    return {"type": t, "fields": fields, "issue_date": None, "expiry_date": expires}


def test_visa_pack_copies_answers_from_every_document() -> None:
    docs = [
        doc("residence_visa", {"file_number": "201/2024/1234567", "sponsor": "Acme LLC"}),
        doc("passport", {"passport_number": "N1234567", "name_en": "Aisha Rahman"}, "2030-05-01"),
        doc("health_insurance", {"policy_number": "POL-9", "insurer": "Sample Health"}),
    ]
    pack = build(DocType.RESIDENCE_VISA, docs, "Aisha Rahman")
    got = {f["label"]: f["value"] for f in pack["fields"]}
    assert got["Passport number"] == "N1234567"
    assert got["Passport expiry date"] == "2030-05-01"
    assert got["Residence file number"] == "201/2024/1234567"
    assert got["Emirates ID number"] is None  # not in Daftar yet: left empty, never guessed
    assert "201/2024/1234567" in pack["call_script"] and "2027-01-15" in pack["call_script"]
    assert "never" in pack["never"]


def test_links_are_official_and_marked_verified_only_when_checked() -> None:
    for pack in PACKS.values():
        for link in pack.links:
            host = link.url.split("/")[2]
            assert host.endswith(".gov.ae"), link.url
    assert all(x.verified for x in PACKS[DocType.EMIRATES_ID].links)
    assert not next(x for x in PACKS[DocType.RESIDENCE_VISA].links if "gdrfad" in x.url).verified


def test_the_latest_copy_of_each_document_is_used() -> None:
    docs = [
        doc("health_insurance", {"policy_number": "OLD"}, "2026-01-01"),
        doc("health_insurance", {"policy_number": "NEW"}, "2027-06-01"),
    ]
    pack = build(DocType.HEALTH_INSURANCE, docs, "Aisha")
    assert {f["label"]: f["value"] for f in pack["fields"]}["Policy number"] == "NEW"


def test_no_pack_for_other_documents() -> None:
    assert build(DocType.OTHER, [], "Aisha") is None


def test_form_pack_endpoint(new_user) -> None:
    user, stranger = new_user(), new_user()
    eid = user.post("/documents", json={**EID, "person_id": self_person(user)}).json()
    pack = user.get(f"/documents/{eid['id']}/form-pack")
    assert pack.status_code == 200
    fields = {f["label"]: f["value"] for f in pack.json()["fields"]}
    assert fields["Emirates ID number"] == "784-1991-0000101-1"
    assert pack.json()["links"][0]["url"].startswith("https://icp.gov.ae/")
    assert stranger.get(f"/documents/{eid['id']}/form-pack").status_code == 404
