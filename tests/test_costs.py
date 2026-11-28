"""E-015: official fees only, each with its source; anything else [To validate]."""

from __future__ import annotations

from datetime import date

from app.costs import estimate
from tests.test_api import EID, self_person

TODAY = date(2026, 12, 1)
P = {"p1": "Aisha"}


def doc(t, expiry, issue=None):
    return {"person_id": "p1", "type": t, "expiry_date": date.fromisoformat(expiry),
            "issue_date": date.fromisoformat(issue) if issue else None}  # fmt: skip


def test_icp_fees_with_sources_outside_dubai() -> None:
    out = estimate(
        [doc("emirates_id", "2027-01-20", "2025-01-21"), doc("residence_visa", "2027-01-15",
         "2025-01-16"), doc("passport", "2030-05-01")],
        P, TODAY, 90, "AUH",
    )  # fmt: skip
    by = {i["document"]: i for i in out["items"]}
    assert by["Emirates ID"]["amount_aed"] == 300  # 2 years + smart fee
    assert by["Residence visa"]["amount_aed"] == 400  # 2 years + application + smart service
    assert all(i["source"].startswith("https://icp.gov.ae/") for i in by.values())
    assert "Passport" not in by  # not due within 90 days
    assert out["total_aed"] == 700


def test_dubai_and_non_government_fees_are_to_validate() -> None:
    out = estimate(
        [doc("residence_visa", "2027-01-15"), doc("health_insurance", "2026-12-20")],
        P, TODAY, 90, "DXB",
    )  # fmt: skip
    assert out["total_aed"] == 0 and out["to_validate"] == 2
    assert all(i["detail"].startswith("[To validate]") for i in out["items"])


def test_late_emirates_id_shows_the_fine_so_far() -> None:
    out = estimate([doc("emirates_id", "2026-10-01", "2024-10-02")], P, TODAY, 90, "AUH")
    assert "AED 620 so far" in out["items"][0]["detail"]  # 61 days late - 30 grace = 31 x 20


def test_costs_endpoint(new_user) -> None:
    user = new_user()
    user.post("/documents", json={**EID, "person_id": self_person(user)})
    r = user.get("/costs", params={"days": 365})
    assert r.status_code == 200
    assert [i["document"] for i in r.json()["items"]] == ["Emirates ID"]
