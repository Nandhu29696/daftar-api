"""E-022: weather for Home, and place search for trip destinations.

Signed-in users only (so the endpoint isn't a free public proxy). Positions are rounded before
use and never stored; see app/weather.py.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.concurrency import run_in_threadpool

from app import weather
from app.auth import User
from app.errors import api_error

router = APIRouter(tags=["weather"])

Weather = Annotated[weather.WeatherService, Depends(weather.get_weather)]


def _unavailable():
    return api_error(503, "weather_unavailable", "Weather isn't available right now.")


@router.get("/weather")
async def get_weather(
    _: User,
    service: Weather,
    lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
    lon: Annotated[float | None, Query(ge=-180, le=180)] = None,
) -> Any:
    """Now + 7 days. Without a position (location off or refused): Dubai."""
    located = lat is not None and lon is not None
    if not located:
        name, lat, lon = weather.DEFAULT_CITY
    try:
        out = await run_in_threadpool(service.now_and_next, lat, lon)
    except weather.WeatherError:
        return _unavailable()
    if not located:
        out["place"] = name
    out["located"] = located
    return out


@router.get("/places")
async def search_places(
    _: User,
    service: Weather,
    q: Annotated[str, Query(min_length=2, max_length=80)],
    lang: Literal["en", "ar"] = "en",
) -> Any:
    try:
        return {"places": await run_in_threadpool(service.places, q, lang)}
    except weather.WeatherError:
        return _unavailable()
