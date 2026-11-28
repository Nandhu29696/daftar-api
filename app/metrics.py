"""Seconds and AED per task (D-064), from agent_runs. Feeds Slide 6 and the business model.

    python -m app.metrics                 # last 30 days, local .env
    DAFTAR_ENV=uat python -m app.metrics --days 7

One row per agent: runs, share that succeeded first time, median and 95th-percentile seconds,
average and total AED, average tokens. Then the figure a user feels: a photo read plus the
plan it leads to. Prints numbers only: no user ids, no document contents.
"""

from __future__ import annotations

import argparse
import statistics
from dataclasses import dataclass
from typing import Any

from app.db import as_service

TASKS = {
    "reader": "Read a document photo",
    "planner": "Write the renewal plan",
    "assistant": "Answer a question (Ask Daftar)",
}


@dataclass
class TaskStats:
    agent: str
    runs: int
    ok_share: float
    median_s: float | None
    p95_s: float | None
    avg_aed: float
    total_aed: float
    avg_tokens: int


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round(q * (len(ordered) - 1))))
    return ordered[k]


def summarise(rows: list[dict[str, Any]]) -> list[TaskStats]:
    """Rows of agent_runs (agent, outcome, latency_ms, cost_aed, tokens_in, tokens_out).
    Runs with no model call (the Watcher, a plan with nothing due) are not tasks."""
    out = []
    for agent in TASKS:
        mine = [r for r in rows if r["agent"] == agent and r.get("model")]
        if not mine:
            continue
        secs = [r["latency_ms"] / 1000 for r in mine if r.get("latency_ms") is not None]
        costs = [float(r["cost_aed"] or 0) for r in mine]
        tokens = [int(r["tokens_in"] or 0) + int(r["tokens_out"] or 0) for r in mine]
        out.append(
            TaskStats(
                agent=agent,
                runs=len(mine),
                ok_share=sum(r["outcome"] == "ok" for r in mine) / len(mine),
                median_s=statistics.median(secs) if secs else None,
                p95_s=_percentile(secs, 0.95),
                avg_aed=sum(costs) / len(costs),
                total_aed=sum(costs),
                avg_tokens=round(sum(tokens) / len(tokens)),
            )
        )
    return out


def render(stats: list[TaskStats], days: int) -> str:
    def s(v: float | None) -> str:
        return "-" if v is None else f"{v:.1f}"

    lines = [
        f"Daftar: seconds and AED per task, last {days} days",
        "",
        "| Task | Runs | First-try OK | Median s | p95 s | Avg AED | Total AED | Avg tokens |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for t in stats:
        lines.append(
            f"| {TASKS[t.agent]} | {t.runs} | {t.ok_share:.0%} | {s(t.median_s)} | {s(t.p95_s)}"
            f" | {t.avg_aed:.4f} | {t.total_aed:.4f} | {t.avg_tokens} |"
        )
    by = {t.agent: t for t in stats}
    if "reader" in by and "planner" in by:
        r, p = by["reader"], by["planner"]
        secs = (r.median_s or 0) + (p.median_s or 0)
        lines += [
            "",
            f"Photo to plan (median read + median plan): {secs:.1f} s, "
            f"{r.avg_aed + p.avg_aed:.4f} AED",
        ]
    if not stats:
        lines.append("| (no model runs in this period) |  |  |  |  |  |  |  |")
    return "\n".join(lines)


def fetch(days: int) -> list[dict[str, Any]]:
    with as_service("system:metrics") as conn:
        return conn.execute(
            """select agent::text as agent, outcome::text as outcome, model, latency_ms,
                      cost_aed, tokens_in, tokens_out
                 from public.agent_runs
                where created_at > now() - make_interval(days => %s)""",
            [days],
        ).fetchall()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    print(render(summarise(fetch(args.days)), args.days))
