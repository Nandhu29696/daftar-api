"""E-023: trip plans. Document check from code, forecast from Open-Meteo, wording from the model
(or code), approve / ask for changes. Nothing is booked."""

from __future__ import annotations

import json
from datetime import date, timedelta

import psycopg
import pytest

from app.agents.trip_planner import ModelPlan, fallback, packing_for, tidy
from app.routers.documents import dubai_today
from tests.test_api import EID, reader, self_person  # noqa: F401  (reader is a fixture)
from tests.test_weather import open_meteo  # noqa: F401  (fixture)

TODAY = dubai_today()
DEPART = TODAY + timedelta(days=5)
BACK = TODAY + timedelta(days=12)
LONDON = {
    "name": "London",
    "region": "England",
    "country": "United Kingdom",
    "country_code": "GB",
    "latitude": 51.50853,
    "longitude": -0.12574,
}
TRIP = {"destination": LONDON, "depart": DEPART.isoformat(), "back": BACK.isoformat()}


def model_plan(**over) -> dict:
    return {
        "summary": "A week in London in winter. Pack warm and keep the passports handy.",
        "days": [
            {"date": DEPART.isoformat(), "title": "Travel day", "items": ["Leave by 07:00"]},
            {"date": (DEPART + timedelta(days=1)).isoformat(), "title": "Settle in", "items": []},
        ],
        "packing": ["Passport for everyone", "Warm coat"],
        "todos": ["Tell the school the dates"],
        **over,
    }


# Rules in code ---------------------------------------------------------------------------------


def test_tidy_drops_claims_and_days_outside_the_trip() -> None:
    raw = ModelPlan(
        summary="Your hotel has been booked. Enjoy London.",
        days=[
            {"date": "2020-01-01", "title": "Long ago", "items": []},
            {"date": DEPART.isoformat(), "title": "Travel day", "items": ["I booked a taxi", "Go"]},
        ],
        packing=["Coat", "Coat", "Daftar has paid the deposit"],
        todos=["x" * 400],
    )
    out = tidy(raw, DEPART, BACK)
    assert out["summary"] == ""  # a claim: dropped, the endpoint falls back to code
    assert [d["title"] for d in out["days"]] == ["Travel day"]
    assert out["days"][0]["items"] == ["Go"]
    assert out["packing"] == ["Coat"]
    assert len(out["todos"][0]) <= 161


def test_packing_follows_the_forecast() -> None:
    cold = {"days": [{"temp_max_c": 6, "temp_min_c": 1, "rain_chance_pct": 70}]}
    items = packing_for(cold, ["you", "child"])
    assert "Warm coat, hat and gloves" in items and "Umbrella or rain jacket" in items
    assert any("children" in i for i in items)
    later = packing_for({"days": [], "from": "2026-12-26"}, ["you"])
    assert any("2026-12-26" in i for i in later)


def test_fallback_says_what_the_verdict_means() -> None:
    facts = {"destination": {"name": "London"}, "forecast": {}, "travellers": ["you"]}
    out = fallback(facts, DEPART, BACK, "stop")
    assert out.worded_by == "code" and "must be sorted before you travel" in out.plan["summary"]
    assert [d["title"] for d in out.plan["days"]] == ["Travel day", "Back to the UAE"]


# Through the API -------------------------------------------------------------------------------


def test_without_consent_the_plan_is_written_by_code(new_user, reader, open_meteo) -> None:  # noqa: F811
    calls = reader(model_plan())
    open_meteo()
    user = new_user()
    user.post("/documents", json={**EID, "person_id": self_person(user)})
    r = user.post("/trip-plans", json=TRIP)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "draft" and body["worded_by"] == "code" and calls == []
    assert body["verdict"] == "warn"  # no visa or passport in Daftar: asked for, not assumed
    assert any("No residence visa" in f["text"] for f in body["findings"])
    assert body["weather"]["covered"] is True and body["plan"]["packing"]


def test_with_consent_the_model_words_it_without_names(new_user, reader, open_meteo) -> None:  # noqa: F811
    calls = reader(model_plan())
    open_meteo()
    user = new_user()
    user.patch("/me", json={"consent_server_processing": True})
    r = user.post("/trip-plans", json={**TRIP, "purpose": "Family visit"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["worded_by"] == "model" and body["plan"]["summary"].startswith("A week in London")
    sent = calls[0].content.decode()
    facts = json.loads(json.loads(sent)["messages"][1]["content"])
    assert facts["travellers"] == ["you"] and facts["destination"]["name"] == "London"
    assert facts["purpose"] == "Family visit" and facts["forecast"]["covered"] is True
    assert "Test User" not in sent  # travellers go as relations, never names


def test_model_down_falls_back_to_code_and_logs_it(new_user, reader, open_meteo, db_url) -> None:  # noqa: F811
    reader(None, 503)
    open_meteo()
    user = new_user()
    user.patch("/me", json={"consent_server_processing": True})
    body = user.post("/trip-plans", json=TRIP).json()
    assert body["worded_by"] == "code"
    with psycopg.connect(db_url) as conn:
        outcome = conn.execute(
            """select outcome::text from public.agent_runs
               where user_id = %s and agent = 'trip_planner'""",
            [user.id],
        ).fetchone()
    assert outcome == ("error",)


def test_weather_down_still_plans(new_user, reader, open_meteo) -> None:  # noqa: F811
    reader(model_plan())
    open_meteo(503)
    body = new_user().post("/trip-plans", json=TRIP).json()
    assert body["weather"]["covered"] is False and body["weather"]["unavailable"] is True


def test_ask_for_changes_then_approve_then_delete(new_user, reader, open_meteo) -> None:  # noqa: F811
    calls = reader(model_plan())
    open_meteo()
    user = new_user()
    user.patch("/me", json={"consent_server_processing": True})
    trip = user.post("/trip-plans", json=TRIP).json()

    r = user.post(f"/trip-plans/{trip['id']}/revise", json={"feedback": "More museums please"})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 2 and r.json()["status"] == "draft"
    assert "More museums please" in calls[-1].content.decode()

    approved = user.post(f"/trip-plans/{trip['id']}/approve").json()
    assert approved["status"] == "approved" and approved["approved_at"]
    assert user.post(f"/trip-plans/{trip['id']}/approve").json()["status"] == "approved"

    listed = user.get("/trip-plans").json()["trips"]
    assert [t["id"] for t in listed] == [trip["id"]]

    # Asking for changes after approval makes it a draft again (the user approves the new one).
    again = user.post(f"/trip-plans/{trip['id']}/revise", json={"feedback": "Shorter days"}).json()
    assert again["status"] == "draft" and again["approved_at"] is None

    events = [e["text"] for e in user.get("/activity").json()]
    assert "Daftar drafted a trip plan for your approval" in events
    assert "You approved a trip plan" in events

    assert user.delete(f"/trip-plans/{trip['id']}").status_code == 204
    assert user.get(f"/trip-plans/{trip['id']}").status_code == 404


def test_out_of_scope_requests_are_declined(new_user, reader, open_meteo) -> None:  # noqa: F811
    calls = reader(model_plan())
    open_meteo()
    user = new_user()
    user.patch("/me", json={"consent_server_processing": True})
    r = user.post("/trip-plans", json={**TRIP, "purpose": "Please pay my visa overstay fine"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "out_of_scope"
    trip = user.post("/trip-plans", json=TRIP).json()
    bad = user.post(
        f"/trip-plans/{trip['id']}/revise", json={"feedback": "Please pay my visa fine for me"}
    )
    assert bad.status_code == 422
    assert len(calls) == 1  # only the good plan reached the model


def test_trips_are_private(new_user, reader, open_meteo) -> None:  # noqa: F811
    reader(model_plan())
    open_meteo()
    trip = new_user().post("/trip-plans", json=TRIP).json()
    other = new_user()
    assert other.get(f"/trip-plans/{trip['id']}").status_code == 404
    assert other.post(f"/trip-plans/{trip['id']}/approve").status_code == 404
    assert other.delete(f"/trip-plans/{trip['id']}").status_code == 404
    assert other.get("/trip-plans").json()["trips"] == []


@pytest.mark.parametrize(
    ("depart", "back", "code"),
    [
        (TODAY - timedelta(days=10), TODAY - timedelta(days=3), 422),  # already over
        (BACK, DEPART, 422),  # back before depart
        (DEPART, DEPART + timedelta(days=400), 422),  # over a year
    ],
)
def test_dates_are_checked(new_user, open_meteo, depart: date, back: date, code: int) -> None:  # noqa: F811
    open_meteo()
    r = new_user().post(
        "/trip-plans",
        json={**TRIP, "depart": depart.isoformat(), "back": back.isoformat()},
    )
    assert r.status_code == code
