"""Weather (E-022): today's weather and the next days, for Home and for trip plans.

Data from Open-Meteo (https://open-meteo.com), free, no API key, CC BY 4.0: the app shows
"Weather data by Open-Meteo.com". The TripMate project used OpenWeather through an MCP server;
Open-Meteo gives the same current + daily data (16 days instead of 5) with no secret to keep.

Privacy: the phone's position is rounded to 2 decimals (about 1 km) before it leaves Daftar,
is never stored or logged, and only goes to Open-Meteo. The place name on Home comes from a
small table of UAE cities, so no reverse-geocoding service sees it either.

Advice lines are written in code from the numbers (heat, rain, UV, fog, wind), never by a model.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
SOURCE = {"name": "Open-Meteo", "url": "https://open-meteo.com/"}
HORIZON_DAYS = 16  # Open-Meteo's daily forecast reaches 16 days ahead
CACHE_SECONDS = 15 * 60
TIMEOUT_SECONDS = 8.0

# WMO weather codes (Open-Meteo docs) -> words and an icon name the app maps to an icon.
_WMO: dict[int, tuple[str, str]] = {
    0: ("Clear sky", "clear"),
    1: ("Mainly clear", "clear"),
    2: ("Partly cloudy", "partly"),
    3: ("Cloudy", "cloudy"),
    45: ("Fog", "fog"),
    48: ("Fog", "fog"),
    51: ("Light drizzle", "rain"),
    53: ("Drizzle", "rain"),
    55: ("Heavy drizzle", "rain"),
    56: ("Freezing drizzle", "rain"),
    57: ("Freezing drizzle", "rain"),
    61: ("Light rain", "rain"),
    63: ("Rain", "rain"),
    65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"),
    67: ("Freezing rain", "rain"),
    71: ("Light snow", "snow"),
    73: ("Snow", "snow"),
    75: ("Heavy snow", "snow"),
    77: ("Snow grains", "snow"),
    80: ("Rain showers", "rain"),
    81: ("Rain showers", "rain"),
    82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"),
    86: ("Snow showers", "snow"),
    95: ("Thunderstorm", "storm"),
    96: ("Thunderstorm with hail", "storm"),
    99: ("Thunderstorm with hail", "storm"),
}

# Where Home's weather is when the phone gives no location, and names for nearby positions.
UAE_CITIES: list[tuple[str, float, float]] = [
    ("Dubai", 25.2048, 55.2708),
    ("Abu Dhabi", 24.4539, 54.3773),
    ("Sharjah", 25.3463, 55.4209),
    ("Ajman", 25.4052, 55.5136),
    ("Umm Al Quwain", 25.5647, 55.5552),
    ("Ras Al Khaimah", 25.8007, 55.9762),
    ("Fujairah", 25.1288, 56.3265),
    ("Al Ain", 24.2075, 55.7447),
]
DEFAULT_CITY = UAE_CITIES[0]
NEAR_KM = 30.0


class WeatherError(RuntimeError):
    """Open-Meteo did not answer, or answered something unusable."""


def condition(code: int | None) -> tuple[str, str]:
    return _WMO.get(int(code) if code is not None else -1, ("Unknown", "cloudy"))


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    a = (
        math.sin((lat2 - lat1) * p / 2) ** 2
        + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(a))


def nearest_uae_city(lat: float, lon: float) -> str | None:
    """The UAE city within NEAR_KM of the position, else None ("Your location")."""
    name, km = min(((n, _km(lat, lon, la, lo)) for n, la, lo in UAE_CITIES), key=lambda x: x[1])
    return name if km <= NEAR_KM else None


def advice(current: dict[str, Any], today: dict[str, Any] | None) -> list[str]:
    """At most two practical lines for today, from the numbers. Most important first."""
    out: list[str] = []
    hottest = (today or {}).get("temp_max_c") or current.get("temperature_c") or 0
    rain = (today or {}).get("rain_chance_pct") or 0
    uv = (today or {}).get("uv_index_max") or 0
    icon = current.get("icon")
    if icon == "storm" or rain >= 50:
        out.append("Rain likely: roads can flood, so allow extra time for appointments.")
    if hottest >= 42:
        out.append("Extreme heat: do outdoor errands before 10:00 or after 17:00 and carry water.")
    elif hottest >= 38:
        out.append("Very hot: plan outdoor errands and queues for the morning.")
    if icon == "fog":
        out.append("Fog: allow extra time on the roads.")
    if (current.get("wind_kmh") or 0) >= 40:
        out.append("Strong wind: dust is likely outdoors.")
    if uv >= 8:
        out.append("UV is very high: shade and sunscreen if you're out at midday.")
    if not out:
        out.append("A good day for errands.")
    return out[:2]


def _round(x: float) -> float:
    return round(float(x), 2)


@dataclass
class _Cached:
    at: float
    value: Any


class WeatherService:
    """Calls Open-Meteo with a small in-memory cache (15 minutes per rounded position)."""

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(timeout=TIMEOUT_SECONDS, transport=transport)
        self._cache: dict[tuple, _Cached] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        key = (url, tuple(sorted(params.items())))
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit.at < CACHE_SECONDS:
                return hit.value
        try:
            r = self._client.get(url, params=params)
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as err:
            raise WeatherError(f"Open-Meteo request failed: {type(err).__name__}") from err
        with self._lock:
            if len(self._cache) > 2000:
                self._cache.clear()
            self._cache[key] = _Cached(now, data)
        return data

    def now_and_next(self, lat: float, lon: float, days: int = 7) -> dict[str, Any]:
        """Current weather + `days` daily summaries + advice, for Home."""
        lat, lon = _round(lat), _round(lon)
        data = self._get(
            FORECAST_URL,
            {
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                "weather_code,wind_speed_10m,is_day",
                "daily": _DAILY,
                "timezone": "auto",
                "forecast_days": max(1, min(days, HORIZON_DAYS)),
            },
        )
        try:
            c = data["current"]
            text, icon = condition(c.get("weather_code"))
            current = {
                "temperature_c": round(c["temperature_2m"]),
                "feels_like_c": round(c["apparent_temperature"]),
                "humidity_pct": c.get("relative_humidity_2m"),
                "wind_kmh": round(c.get("wind_speed_10m") or 0),
                "condition": text,
                "icon": icon,
                "is_day": bool(c.get("is_day", 1)),
            }
        except (KeyError, TypeError) as err:
            raise WeatherError("Open-Meteo answer had no current weather") from err
        daily = _days(data)
        return {
            "place": nearest_uae_city(lat, lon),
            "timezone": data.get("timezone"),
            "current": current,
            "days": daily,
            "advice": advice(current, daily[0] if daily else None),
            "source": SOURCE,
        }

    def daily_between(self, lat: float, lon: float, start: date, end: date, today: date) -> dict:
        """Daily forecast for the trip days that fall within the forecast horizon.

        `covered` is False when the trip starts later than Open-Meteo can see; `from` then says
        the first day a forecast will be available.
        """
        last = date.fromordinal(today.toordinal() + HORIZON_DAYS - 1)
        first_day = max(start, today)
        if first_day > last or end < today:
            return {
                "covered": False,
                "days": [],
                "from": date.fromordinal(start.toordinal() - HORIZON_DAYS + 1).isoformat(),
                "source": SOURCE,
            }
        data = self._get(
            FORECAST_URL,
            {
                "latitude": _round(lat),
                "longitude": _round(lon),
                "daily": _DAILY,
                "timezone": "auto",
                "start_date": first_day.isoformat(),
                "end_date": min(end, last).isoformat(),
            },
        )
        return {"covered": True, "days": _days(data), "from": None, "source": SOURCE}

    def places(self, query: str, language: str = "en", count: int = 6) -> list[dict[str, Any]]:
        """Cities matching a name, for choosing a trip destination."""
        q = query.strip()
        if len(q) < 2:
            return []
        data = self._get(
            GEOCODE_URL,
            {"name": q, "count": count, "language": language, "format": "json"},
        )
        out = []
        for p in data.get("results") or []:
            try:
                out.append(
                    {
                        "name": p["name"],
                        "region": p.get("admin1"),
                        "country": p.get("country"),
                        "country_code": p.get("country_code"),
                        "latitude": p["latitude"],
                        "longitude": p["longitude"],
                        "timezone": p.get("timezone"),
                    }
                )
            except KeyError:
                continue
        return out


_DAILY = (
    "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,uv_index_max"
)


def _days(data: dict[str, Any]) -> list[dict[str, Any]]:
    d = data.get("daily") or {}
    out = []
    for i, day in enumerate(d.get("time") or []):

        def at(key: str, i: int = i) -> Any:
            values = d.get(key) or []
            return values[i] if i < len(values) else None

        text, icon = condition(at("weather_code"))
        tmax, tmin = at("temperature_2m_max"), at("temperature_2m_min")
        out.append(
            {
                "date": day,
                "condition": text,
                "icon": icon,
                "temp_max_c": round(tmax) if tmax is not None else None,
                "temp_min_c": round(tmin) if tmin is not None else None,
                "rain_chance_pct": at("precipitation_probability_max"),
                "uv_index_max": at("uv_index_max"),
            }
        )
    return out


_shared: WeatherService | None = None


def get_weather() -> WeatherService:
    """FastAPI dependency: one client (and cache) per process."""
    global _shared
    if _shared is None:
        _shared = WeatherService()
    return _shared
