"""E-022: weather from Open-Meteo, faked here; advice written in code."""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from app import weather
from app.weather import WeatherService, advice, nearest_uae_city

FORECAST = {
    "timezone": "Asia/Dubai",
    "current": {
        "temperature_2m": 31.4,
        "apparent_temperature": 35.2,
        "relative_humidity_2m": 60,
        "weather_code": 1,
        "wind_speed_10m": 14.0,
        "is_day": 1,
    },
    "daily": {
        "time": ["2026-11-28", "2026-11-29"],
        "weather_code": [1, 63],
        "temperature_2m_max": [32.6, 29.0],
        "temperature_2m_min": [22.1, 21.0],
        "precipitation_probability_max": [5, 70],
        "uv_index_max": [6.5, 4.0],
    },
}
PLACES = {
    "results": [
        {
            "name": "London",
            "admin1": "England",
            "country": "United Kingdom",
            "country_code": "GB",
            "latitude": 51.50853,
            "longitude": -0.12574,
            "timezone": "Europe/London",
        }
    ]
}


def fake(calls: list[httpx.Request] | None = None, status: int = 200) -> WeatherService:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        if status != 200:
            return httpx.Response(status)
        body = PLACES if "geocoding" in request.url.host else FORECAST
        return httpx.Response(200, json=body)

    return WeatherService(transport=httpx.MockTransport(handler))


def test_now_and_next_reads_current_daily_and_names_the_city() -> None:
    calls: list[httpx.Request] = []
    out = fake(calls).now_and_next(25.20481234, 55.27077777)
    assert out["place"] == "Dubai"
    assert out["current"]["temperature_c"] == 31 and out["current"]["condition"] == "Mainly clear"
    assert [d["icon"] for d in out["days"]] == ["clear", "rain"]
    assert out["days"][1]["rain_chance_pct"] == 70
    assert out["source"]["name"] == "Open-Meteo"
    # The position is rounded to about 1 km before it leaves Daftar.
    assert calls[0].url.params["latitude"] == "25.2" and calls[0].url.params["longitude"] == "55.27"


def test_the_cache_avoids_a_second_call() -> None:
    calls: list[httpx.Request] = []
    service = fake(calls)
    service.now_and_next(25.2, 55.27)
    service.now_and_next(25.2001, 55.2701)  # same rounded position
    assert len(calls) == 1


def test_far_from_a_uae_city_has_no_name() -> None:
    assert nearest_uae_city(25.35, 55.40) == "Sharjah"
    assert nearest_uae_city(51.5, -0.12) is None


@pytest.mark.parametrize(
    ("hot", "rain", "uv", "expect"),
    [
        (44, 0, 5, "Extreme heat"),
        (39, 0, 5, "Very hot"),
        (30, 60, 5, "Rain likely"),
        (30, 0, 9, "UV is very high"),
        (28, 0, 4, "A good day for errands."),
    ],
)
def test_advice_comes_from_the_numbers(hot, rain, uv, expect) -> None:
    lines = advice(
        {"temperature_c": hot, "icon": "clear", "wind_kmh": 10},
        {"temp_max_c": hot, "rain_chance_pct": rain, "uv_index_max": uv},
    )
    assert lines[0].startswith(expect) and len(lines) <= 2


def test_trip_days_beyond_the_horizon_say_when_a_forecast_comes() -> None:
    calls: list[httpx.Request] = []
    today = date(2026, 11, 28)
    out = fake(calls).daily_between(51.5, -0.12, date(2027, 1, 10), date(2027, 1, 20), today)
    assert out == {
        "covered": False,
        "days": [],
        "from": "2026-12-26",
        "source": weather.SOURCE,
    }
    assert calls == []


def test_trip_days_inside_the_horizon_are_asked_for_those_dates() -> None:
    calls: list[httpx.Request] = []
    today = date(2026, 11, 28)
    out = fake(calls).daily_between(51.5, -0.12, date(2026, 11, 28), date(2027, 1, 5), today)
    assert out["covered"] and len(out["days"]) == 2
    assert calls[0].url.params["start_date"] == "2026-11-28"
    assert calls[0].url.params["end_date"] == "2026-12-13"  # 16 days, not the whole trip


def test_places_lists_cities() -> None:
    [london] = fake().places("Lond")
    assert london["country"] == "United Kingdom" and london["latitude"] == 51.50853
    assert fake().places("L") == []


def test_open_meteo_down_is_a_weather_error() -> None:
    with pytest.raises(weather.WeatherError):
        fake(status=502).now_and_next(25.2, 55.27)


# Through the API -----------------------------------------------------------------------------


@pytest.fixture
def open_meteo():
    from app.main import app

    def use(status: int = 200) -> list[httpx.Request]:
        calls: list[httpx.Request] = []
        app.dependency_overrides[weather.get_weather] = lambda: fake(calls, status)
        return calls

    yield use
    app.dependency_overrides.pop(weather.get_weather, None)


def test_weather_endpoint_without_location_is_dubai(new_user, open_meteo) -> None:
    calls = open_meteo()
    r = new_user().get("/weather")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["place"] == "Dubai" and body["located"] is False
    assert calls[0].url.params["latitude"] == "25.2"


def test_weather_endpoint_with_location(new_user, open_meteo) -> None:
    open_meteo()
    r = new_user().get("/weather", params={"lat": 24.45, "lon": 54.38})
    assert r.json()["place"] == "Abu Dhabi" and r.json()["located"] is True
    assert new_user().get("/weather", params={"lat": 120, "lon": 0}).status_code == 422


def test_weather_needs_sign_in_and_reports_outages(client, new_user, open_meteo) -> None:
    open_meteo(503)
    assert client.get("/weather").status_code == 401
    r = new_user().get("/weather")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "weather_unavailable"


def test_places_endpoint(new_user, open_meteo) -> None:
    open_meteo()
    r = new_user().get("/places", params={"q": "London"})
    assert r.json()["places"][0]["name"] == "London"
    assert new_user().get("/places", params={"q": "L"}).status_code == 422
