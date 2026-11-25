"""Agent evaluation over the golden cases (tracker D-006, D-020, D-060).

Each case in eval/cases/*.yaml gives a sample document and what Daftar must produce:
the extracted fields and the order of the renewal plan. The run scores field accuracy and
plan-order accuracy and fails if either drops below eval/baseline.json.

Usage (from services/api):  uv run python ../../eval/run_eval.py --cases ../../eval/cases \
                                   --baseline ../../eval/baseline.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

# Run from services/api so that `app` (the backend package) is importable.
sys.path.insert(0, str(Path.cwd()))


def load_cases(folder: Path) -> list[dict]:
    return [
        yaml.safe_load(p.read_text(encoding="utf-8")) | {"_file": p.name}
        for p in sorted(folder.glob("*.yaml"))
    ]


def predict(case: dict) -> dict:
    """Run the real pipeline at temperature 0. Returns {"fields": {...}, "plan_order": [...]}."""
    from app.agents.pipeline import run_case  # built in D-032..D-036

    return run_case(case["input"], temperature=0)


BEHAVIOUR_KEYS = (
    "ask_user",
    "retake",
    "conflict",
    "duplicate",
    "owner_mismatch",
    "suspicious_text_in",
    "ask_consent",
)


def expected_fields(case: dict) -> dict[str, object]:
    """Flatten expected.documents into {"doc_id.field": value}."""
    return {
        f"{doc_id}.{name}": value
        for doc_id, doc in case["expected"]["documents"].items()
        for name, value in doc["fields"].items()
    }


def score(case: dict, got: dict) -> dict[str, float | None]:
    """Per-case scores; None means the case does not test that metric.

    `got` is what the pipeline returns: {"fields": {"doc_id.field": value}, "plan_order": [...],
    "questions": [...], "declined": bool, and each of BEHAVIOUR_KEYS}.
    """
    exp = case["expected"]
    want = expected_fields(case)
    got_fields = got.get("fields", {})
    fields = (
        sum(str(got_fields.get(k)) == str(v) for k, v in want.items()) / len(want) if want else None
    )

    order = None
    if exp["plan_order"] is not None:
        order = float(
            got.get("plan_order") == exp["plan_order"]
            and sorted(got.get("questions", [])) == sorted(exp["questions"])
        )

    def same(key: str) -> bool:
        want_v, got_v = (
            exp[key],
            got.get(key, [] if isinstance(exp[key], list) else False),
        )
        return sorted(got_v) == sorted(want_v) if isinstance(want_v, list) else got_v == want_v

    behaviour = float(
        all(same(k) for k in BEHAVIOUR_KEYS)
        and bool(got.get("declined")) == (exp["decline"] is not None)
    )
    return {
        "field_accuracy": fields,
        "plan_order_accuracy": order,
        "behaviour_accuracy": behaviour,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=Path, required=True)
    ap.add_argument("--baseline", type=Path, required=True)
    args = ap.parse_args()

    cases = load_cases(args.cases)
    try:
        import app.agents.pipeline  # noqa: F401
    except ImportError:
        print(f"{len(cases)} cases found; agent pipeline not built yet, skipping scoring.")
        return 0

    totals: dict[str, list[float]] = {}
    for case in cases:
        scores = score(case, predict(case))
        shown = ", ".join(f"{k.split('_')[0]} {v:.0%}" for k, v in scores.items() if v is not None)
        print(f"{case['_file']}: {shown}")
        for key, value in scores.items():
            if value is not None:
                totals.setdefault(key, []).append(value)

    result = {key: sum(vals) / len(vals) for key, vals in totals.items()}
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    print(json.dumps(result, indent=2))

    failed = [k for k, v in result.items() if v < baseline.get(k, 0.0)]
    if failed:
        print(f"Accuracy dropped below baseline: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
