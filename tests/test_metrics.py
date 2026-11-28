"""D-064: seconds and AED per task from agent_runs."""

from __future__ import annotations

from app.metrics import render, summarise


def run(agent, ms, aed, outcome="ok", model="m"):
    return {"agent": agent, "outcome": outcome, "model": model, "latency_ms": ms,
            "cost_aed": aed, "tokens_in": 3000, "tokens_out": 300}  # fmt: skip


def test_per_task_seconds_and_cost() -> None:
    rows = [
        run("reader", 5000, 0.002), run("reader", 7000, 0.004, "retried"),
        run("planner", 1500, 0.001),
        run("planner", None, 0, model=None),  # nothing due: no model call, not a task
        run("watcher", None, 0, model=None),
    ]  # fmt: skip
    stats = {t.agent: t for t in summarise(rows)}
    assert set(stats) == {"reader", "planner"}
    assert stats["reader"].runs == 2 and stats["reader"].ok_share == 0.5
    assert stats["reader"].median_s == 6.0 and stats["reader"].p95_s == 7.0
    assert abs(stats["reader"].avg_aed - 0.003) < 1e-9
    assert stats["planner"].runs == 1

    text = render(list(stats.values()), 7)
    assert "Read a document photo | 2 | 50% | 6.0 | 7.0" in text
    assert "Photo to plan (median read + median plan): 7.5 s, 0.0040 AED" in text


def test_empty_period() -> None:
    assert "no model runs" in render(summarise([]), 30)
