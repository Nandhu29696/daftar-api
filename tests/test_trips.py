"""E-014: trip check before travel, from the user's own documents."""

from __future__ import annotations

from datetime import date

from app.trips import check
from tests.test_api import EID, self_person

TODAY = date(2026, 12, 1)
P = {"p1": "Aisha"}


def doc(t, expiry):
    return {"person_id": "p1", "type": t, "expiry_date": date.fromisoformat(expiry)}


def test_all_valid_is_ok() -> None:
    docs = [doc("residence_visa", "2028-01-01"), doc("passport", "2030-01-01")]
    found = check(P, docs, date(2026, 12, 20), date(2027, 1, 5), TODAY)
    assert {f.level for f in found} == {"ok"}


def test_visa_expiring_during_the_trip_stops() -> None:
    docs = [doc("residence_visa", "2027-01-01"), doc("passport", "2030-01-01")]
    found = check(P, docs, date(2026, 12, 20), date(2027, 1, 5), TODAY)
    assert found[0].level == "stop" and "Renew it before you travel" in found[0].text
    assert found[0].source.startswith("https://icp.gov.ae/")


def test_passport_under_six_months_after_return_warns() -> None:
    docs = [doc("residence_visa", "2028-01-01"), doc("passport", "2027-04-01")]
    found = check(P, docs, date(2026, 12, 20), date(2027, 1, 5), TODAY)
    assert [f.level for f in found if "Passport" in f.text] == ["warn"]


def test_more_than_180_days_outside_stops_with_the_official_source() -> None:
    docs = [doc("residence_visa", "2029-01-01"), doc("passport", "2032-01-01")]
    found = check(P, docs, date(2027, 1, 1), date(2027, 7, 15), TODAY)
    assert found[0].level == "stop" and "195 days" in found[0].text
    assert found[0].source.startswith("https://u.ae/")


def test_missing_documents_are_asked_for_not_assumed() -> None:
    found = check(P, [], date(2026, 12, 20), date(2027, 1, 5), TODAY)
    assert all(f.level == "warn" for f in found) and len(found) == 2


def test_trip_check_endpoint(new_user) -> None:
    user = new_user()
    user.post("/documents", json={**EID, "person_id": self_person(user)})
    r = user.post("/trip-check", json={"depart": "2027-01-10", "back": "2027-02-01"})
    assert r.status_code == 200
    texts = [f["text"] for f in r.json()["findings"]]
    assert any("Emirates ID expires on 20 Jan 2027" in t for t in texts)
    bad = user.post("/trip-check", json={"depart": "2027-02-01", "back": "2027-01-01"})
    assert bad.status_code == 422


def test_already_expired_and_before_leaving_are_said_plainly() -> None:
    """Phone check 28 Nov: insurance that ended 18 Nov said 'while you are away'."""
    docs = [
        doc("residence_visa", "2028-01-01"),
        doc("passport", "2030-01-01"),
        doc("health_insurance", "2026-11-18"),
        doc("emirates_id", "2026-12-10"),
    ]
    found = check(P, docs, date(2026, 12, 20), date(2027, 1, 5), TODAY)
    texts = [f.text for f in found]
    assert "Health insurance expired on 18 Nov 2026. Renew it before you travel." in texts
    assert (
        "Emirates ID expires on 10 Dec 2026, before you leave. Renew it before you travel." in texts
    )
