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


def score(case: dict, got: dict) -> tuple[float, bool]:
    want_fields: dict = case["expected"]["fields"]
    hits = sum(1 for k, v in want_fields.items() if str(got.get("fields", {}).get(k)) == str(v))
    field_acc = hits / len(want_fields) if want_fields else 1.0
    order_ok = got.get("plan_order") == case["expected"]["plan_order"]
    return field_acc, order_ok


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

    field_scores, order_hits = [], 0
    for case in cases:
        field_acc, order_ok = score(case, predict(case))
        field_scores.append(field_acc)
        order_hits += order_ok
        print(f"{case['_file']}: fields {field_acc:.0%}, order {'ok' if order_ok else 'WRONG'}")

    result = {
        "field_accuracy": sum(field_scores) / len(field_scores) if field_scores else 0.0,
        "plan_order_accuracy": order_hits / len(cases) if cases else 0.0,
    }
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    print(json.dumps(result, indent=2))

    failed = [k for k, v in result.items() if v < baseline.get(k, 0.0)]
    if failed:
        print(f"Accuracy dropped below baseline: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
