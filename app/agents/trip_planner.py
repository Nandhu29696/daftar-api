"""Trip planner (E-023): a day-by-day trip plan, packing and to-do list, for the user to approve.

Adapted from the TripMate project's itinerary agent + human approval step, inside Daftar's
safety model:
- the document check (visa, passport, Emirates ID, insurance, 180 days outside) is done by code
  (app/trips.py) with official sources; the model is told the findings and may not change them;
- the forecast comes from Open-Meteo (app/weather.py), not from the model;
- the model only words the plan; its output is schema-checked, trimmed, and any line claiming
  something was booked, paid or reserved is dropped;
- when the model is unavailable or the user hasn't allowed server processing, the plan is
  written by code from the same facts (`worded_by = "code"`), so the feature still works.
Travellers reach the model as relations ("you", "child"), never names.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.gateway import GatewayResult, ModelGateway

PROMPT = (Path(__file__).parent / "prompts" / "trip_planner.md").read_text(encoding="utf-8")
MAX_DAYS = 10
MAX_ITEMS = 4
MAX_PACKING = 14
MAX_TODOS = 6
MAX_TEXT = 160
MAX_SUMMARY = 320

_CLAIMS = re.compile(
    r"\b(?:I|we|Daftar)(?: have|'ve| has)?\s+(?:already\s+)?(?:booked|reserved|paid|submitted|"
    r"applied|purchased|bought)\b|\b(?:has|have) been (?:booked|reserved|paid|purchased)\b|"
    r"\b(?:is|are) (?:booked|reserved|confirmed|paid)\b",
    re.IGNORECASE,
)


class Day(BaseModel):
    date: str
    title: str = Field(max_length=400)
    items: list[str] = Field(default_factory=list, max_length=20)


class ModelPlan(BaseModel):
    summary: str = Field(max_length=2000)
    days: list[Day] = Field(default_factory=list, max_length=40)
    packing: list[str] = Field(default_factory=list, max_length=40)
    todos: list[str] = Field(default_factory=list, max_length=20)


@dataclass
class Worded:
    plan: dict[str, Any]
    worded_by: Literal["model", "code"]
    run: GatewayResult | None = None


def _clean(text: str, limit: int = MAX_TEXT) -> str | None:
    t = " ".join(str(text).split())
    if not t or _CLAIMS.search(t):
        return None
    return t if len(t) <= limit else t[:limit].rsplit(" ", 1)[0] + "…"


def _clean_list(items: list[str], limit: int) -> list[str]:
    out = []
    for i in items:
        c = _clean(i)
        if c and c not in out:
            out.append(c)
    return out[:limit]


def tidy(raw: ModelPlan, depart: date, back: date) -> dict[str, Any]:
    """Keep only what fits the rules: dates inside the trip, short lines, no action claims."""
    days = []
    for d in raw.days:
        try:
            when = date.fromisoformat(d.date[:10])
        except ValueError:
            continue
        title = _clean(d.title)
        if not title or not depart <= when <= back:
            continue
        days.append(
            {"date": when.isoformat(), "title": title, "items": _clean_list(d.items, MAX_ITEMS)}
        )
    days.sort(key=lambda d: d["date"])
    summary = _clean(raw.summary, MAX_SUMMARY) if raw.summary else None
    return {
        "summary": summary or "",
        "days": days[:MAX_DAYS],
        "packing": _clean_list(raw.packing, MAX_PACKING),
        "todos": _clean_list(raw.todos, MAX_TODOS),
    }


def word(
    gateway: ModelGateway,
    facts: dict[str, Any],
    depart: date,
    back: date,
) -> Worded:
    """The model's plan. Raises GatewayError, or ValueError/ValidationError on a bad answer."""
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": json.dumps(facts, ensure_ascii=False, default=str)},
    ]
    raw, run = gateway.chat_json("planner", messages, ModelPlan)
    plan = tidy(raw, depart, back)
    if not plan["summary"] or not plan["packing"]:
        raise ValueError("model plan missing summary or packing")
    return Worded(plan, "model", run)


# Written by code when the model isn't used ------------------------------------------------------

_VERDICT_LINE = {
    "stop": "One document must be sorted before you travel: see the red item below.",
    "warn": "Check the warnings below before you go.",
    "ok": "Your documents in Daftar cover the whole trip.",
}


def fallback(facts: dict[str, Any], depart: date, back: date, verdict: str) -> Worded:
    """A plain plan from the same facts: travel days, packing from the forecast, usual to-dos."""
    dest = facts["destination"]["name"]
    days_away = (back - depart).days
    nights = f"{days_away} {'night' if days_away == 1 else 'nights'}"
    summary = f"{dest}, {nights} away. {_VERDICT_LINE.get(verdict, '')}".strip()
    days = [
        {
            "date": depart.isoformat(),
            "title": "Travel day",
            "items": [
                "Passports, Emirates IDs and visas in your hand luggage",
                "Leave for the airport with time to spare",
            ],
        }
    ]
    if back > depart:
        days.append(
            {
                "date": back.isoformat(),
                "title": "Back to the UAE",
                "items": [
                    "Keep your Emirates ID ready for arrival",
                    "Check Daftar's Home for what's due",
                ],
            }
        )
    return Worded(
        {
            "summary": summary,
            "days": days,
            "packing": packing_for(facts.get("forecast") or {}, facts.get("travellers") or []),
            "todos": [
                "Tell your employer (and school, for children) the dates you're away",
                "Turn on roaming or get a local SIM",
                "Arrange the home, car and any pets while you're away",
                "Pack regular medicines with their prescriptions",
            ],
        },
        "code",
    )


def packing_for(forecast: dict[str, Any], travellers: list[str]) -> list[str]:
    items = [
        "Passport for everyone travelling",
        "Emirates ID for everyone travelling",
        "Phone charger and travel adapter",
        "Regular medicines",
    ]
    days = forecast.get("days") or []
    highs = [d["temp_max_c"] for d in days if d.get("temp_max_c") is not None]
    lows = [d["temp_min_c"] for d in days if d.get("temp_min_c") is not None]
    rain = max((d.get("rain_chance_pct") or 0 for d in days), default=0)
    if not days:
        items.append(
            "Clothes for the season there (forecast from "
            f"{forecast.get('from') or 'closer to the date'})"
        )
    else:
        if lows and min(lows) <= 5:
            items += ["Warm coat, hat and gloves", "Warm layers"]
        elif lows and min(lows) <= 15:
            items.append("A warm jacket and layers")
        if highs and max(highs) >= 28:
            items += ["Light, breathable clothes", "Sunscreen and sunglasses"]
        if rain >= 40:
            items.append("Umbrella or rain jacket")
    if "child" in travellers:
        items.append("Snacks and something to keep the children busy on the flight")
    return items[:MAX_PACKING]


def facts_for(
    *,
    today: date,
    language: str,
    destination: dict[str, Any],
    depart: date,
    back: date,
    travellers: list[str],
    purpose: str | None,
    feedback: str | None,
    findings: list[dict[str, Any]],
    forecast: dict[str, Any],
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """What the model may see. No names (relations only), no document numbers."""
    return {
        "today": today.isoformat(),
        "language": language,
        "destination": {
            k: destination.get(k) for k in ("name", "region", "country") if destination.get(k)
        },
        "depart": depart.isoformat(),
        "back": back.isoformat(),
        "days": (back - depart).days,
        "travellers": travellers,
        "purpose": purpose,
        "feedback": feedback,
        "previous_plan": previous,
        "document_check": [
            {"level": f["level"], "text": f["text"], "who": f.get("who")} for f in findings
        ],
        "forecast": {
            "covered": forecast.get("covered", False),
            "from": forecast.get("from"),
            "days": forecast.get("days", []),
        },
    }
