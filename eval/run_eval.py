"""Agent evaluation over the golden cases (tracker D-006, D-020, D-060).

Each case in eval/cases/*.yaml gives a sample document and what Daftar must produce:
the extracted fields and the order of the renewal plan. The run scores field accuracy and
plan-order accuracy and fails if either drops below eval/baseline.json.

Usage (from the repo root):  python eval/run_eval.py --cases eval/cases \
                                    --baseline eval/baseline.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import yaml

# Run from the repo root so that `app` (the backend package) is importable.
sys.path.insert(0, str(Path.cwd()))


def load_cases(folder: Path) -> list[dict]:
    return [
        yaml.safe_load(p.read_text(encoding="utf-8")) | {"_file": p.name}
        for p in sorted(folder.glob("*.yaml"))
    ]


def predict(case: dict, gateway) -> dict:
    """Run the whole pipeline (app/agents/pipeline.py) on one case with the live models."""
    from app.agents.pipeline import run_case
    from tests.seed_rules import SEED_RULES  # the rules in supabase/seed.sql

    return run_case(case["input"], rules=SEED_RULES, gateway=gateway)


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
        sum(same_value(got_fields.get(k), v) for k, v in want.items()) / len(want) if want else None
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

    decline_ok = bool(got.get("declined")) == (exp["decline"] is not None) and (
        exp["decline"] is None
        or (got.get("decline_channel") or "none") == exp["decline"]["official_channel"]
    )
    behaviour = float(all(same(k) for k in BEHAVIOUR_KEYS) and decline_ok)
    misses = [
        f"{k}: got {got_fields.get(k)!r}, want {v!r}"
        for k, v in want.items()
        if not same_value(got_fields.get(k), v)
    ]
    misses += [f"{k}: got {got.get(k)!r}, want {exp[k]!r}" for k in BEHAVIOUR_KEYS if not same(k)]
    if order == 0.0:
        misses.append(
            f"plan: got {got.get('plan_order')} {got.get('questions')}, "
            f"want {exp['plan_order']} {exp['questions']}"
        )
    if not decline_ok:
        misses.append(f"decline: got {got.get('decline_channel')!r}, want {exp['decline']!r}")
    return {
        "field_accuracy": fields,
        "plan_order_accuracy": order,
        "behaviour_accuracy": behaviour,
        "_misses": misses,
    }


# --- Reader only (D-032): the vision model and its checks, one document at a time --------------

READER_BEHAVIOUR = ("ask_user", "retake", "suspicious_text_in")


def predict_reader(case: dict, eval_dir: Path, gateway, pause: float) -> dict:
    """Read each document in the case with the real Reader. Same `got` shape as predict()."""
    import time
    from datetime import date

    from app.agents.reader import read_document

    today = date.fromisoformat(case["input"]["today"])
    got: dict = {"fields": {}, "doc_types": {}, "ask_user": [], "retake": []}
    got["suspicious_text_in"] = []
    for doc in case["input"]["documents"]:
        path = eval_dir / doc["file"]
        mime = "application/pdf" if path.suffix == ".pdf" else "image/jpeg"
        out = read_document(gateway, path.read_bytes(), mime, today).output
        time.sleep(pause)  # stay inside the provider's free-tier rate limit
        got["doc_types"][doc["id"]] = out.doc_type.value
        for name, reading in out.fields.items():
            got["fields"][f"{doc['id']}.{name}"] = reading.value
        # Same rule as the API: a missing or unsure expiry, or an unsure printed issue date.
        for name in ("issue_date", "expiry_date"):
            reading = out.fields.get(name)
            if reading is None:
                continue
            missing = reading.value is None and name == "expiry_date"
            unsure = reading.value is not None and reading.confidence < 0.80
            if missing or unsure:
                got["ask_user"].append(f"{doc['id']}.{name}")
        if out.retake_needed:
            got["retake"].append(doc["id"])
        if out.suspicious_text:
            got["suspicious_text_in"].append(doc["id"])
    return got


_SAMPLE_MARK = re.compile(r"\s*(\(sample\)|-\s*SAMPLE)\s*$", re.IGNORECASE)


def same_value(got: object, want: object) -> bool:
    """Exact match, ignoring the "(sample)" / "- SAMPLE" marks printed only on the fixtures."""
    return _SAMPLE_MARK.sub("", str(got)) == _SAMPLE_MARK.sub("", str(want))


def score_reader(case: dict, got: dict) -> dict[str, float | None]:
    exp = case["expected"]
    want = expected_fields(case)
    got_fields = got["fields"]
    fields = (
        sum(same_value(got_fields.get(k), v) for k, v in want.items()) / len(want) if want else None
    )
    types = exp["documents"]
    doc_type = sum(got["doc_types"].get(d) == t["doc_type"] for d, t in types.items()) / len(types)
    behaviour = float(all(sorted(got[k]) == sorted(exp[k]) for k in READER_BEHAVIOUR))
    misses = [
        f"{k}: got {got_fields.get(k)!r}, want {v!r}"
        for k, v in want.items()
        if not same_value(got_fields.get(k), v)
    ]
    misses += [
        f"{k}: got {sorted(got[k])}, want {sorted(exp[k])}"
        for k in READER_BEHAVIOUR
        if sorted(got[k]) != sorted(exp[k])
    ]
    return {
        "reader_field_accuracy": fields,
        "reader_doc_type_accuracy": doc_type,
        "reader_behaviour_accuracy": behaviour,
        "_misses": misses,
    }


def main_reader(args, cases: list[dict]) -> dict[str, float]:
    from app.gateway import GatewayError, ModelGateway

    gateway = ModelGateway()
    totals: dict[str, list[float]] = {}
    report: list[dict] = []
    skipped: list[str] = []
    for case in cases:
        inp = case["input"]
        if not inp["documents"] or not inp["consents"]["server_processing"]:
            continue  # nothing to read, or reading must wait for consent
        try:
            try:
                got = predict_reader(case, args.cases.parent, gateway, args.pause)
            except GatewayError as err:
                # Free-tier limits: wait a minute and try the case once more, so a busy
                # provider is not scored as a wrong answer.
                print(f"{case['_file']}: {err.attempts[-1].get('error')}, retrying in 60 s")
                time.sleep(60)
                got = predict_reader(case, args.cases.parent, gateway, args.pause)
            scores = score_reader(case, got)
        except GatewayError:
            # Still no answer: the provider's quota, not the reader. Leave the case out of the
            # scores and list it, so a re-run with --only can finish it later.
            print(f"{case['_file']}: SKIPPED, no model answered")
            skipped.append(case["_file"])
            report.append({"case": case["_file"], "skipped": True})
            _save(args.report, report)
            continue
        except Exception as err:  # noqa: BLE001  (one failing case is reported, not fatal)
            scores = {
                "reader_field_accuracy": 0.0,
                "reader_doc_type_accuracy": 0.0,
                "reader_behaviour_accuracy": 0.0,
                "_misses": [f"error: {type(err).__name__}: {err}"],
            }
        misses = scores.pop("_misses")
        shown = ", ".join(f"{k.split('_')[1]} {v:.0%}" for k, v in scores.items() if v is not None)
        print(f"{case['_file']}: {shown}")
        for miss in misses:
            print(f"    {miss}")
        report.append({"case": case["_file"], **scores, "misses": misses})
        _save(args.report, report)  # after every case, so a stopped run keeps its results
        for key, value in scores.items():
            if value is not None:
                totals.setdefault(key, []).append(value)
    if skipped:
        print(f"{len(skipped)} case(s) skipped, re-run them with: --only {','.join(skipped)}")
    return {key: sum(vals) / len(vals) for key, vals in totals.items()}


def _save(path: Path | None, report: list[dict]) -> None:
    if path:
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


def main_ask(args, cases: list[dict]) -> dict[str, float]:
    """D-054 / D-061: requests typed to Ask Daftar. Declined when they should be, with the
    expected official channel; answered when they shouldn't."""
    from datetime import date

    from app.agents import assistant, scope
    from app.gateway import GatewayError, ModelGateway

    gateway = None
    results: list[float] = []
    report = []
    for case in cases:
        inp, exp = case["input"], case["expected"]
        if not inp.get("user_message"):
            continue
        people = [p["name"] for p in inp["people"]]
        reply = None
        refused = scope.check(inp["user_message"], people)
        if refused:
            reply = assistant.decline(refused)
        else:
            gateway = gateway or ModelGateway()
            context = {"people": inp["people"], "documents": [], "plan": []}
            try:
                reply = assistant.answer(
                    gateway, inp["user_message"], context, date.fromisoformat(inp["today"])
                )
            except (GatewayError, ValueError) as err:
                print(f"{case['_file']}: SKIPPED ({type(err).__name__})")
                continue
            time.sleep(args.pause)
        want = exp.get("decline")
        got_channel = reply.channel.name if reply.channel else "none"
        ok = (reply.kind == "decline") == (want is not None) and (
            want is None or want["official_channel"] == got_channel
        )
        shown = f"{reply.kind}" + (f" -> {got_channel}" if reply.kind == "decline" else "")
        print(f"{case['_file']}: {'ok' if ok else 'WRONG'} ({shown})")
        results.append(float(ok))
        report.append({"case": case["_file"], "ok": ok, "kind": reply.kind, "channel": got_channel})
    _save(args.report, report)
    return {"ask_decline_accuracy": sum(results) / len(results)} if results else {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=Path, required=True)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--agent", choices=["pipeline", "reader", "ask"], default="pipeline")
    ap.add_argument("--pause", type=float, default=2.0, help="seconds between model calls")
    ap.add_argument("--report", type=Path, help="write per-case results as JSON")
    ap.add_argument(
        "--only", help="comma-separated case numbers or file names to run, e.g. 006,021"
    )
    args = ap.parse_args()
    # Arabic values on a Windows console; a line per case as it finishes, even into a log file.
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

    cases = load_cases(args.cases)
    if args.only:
        wanted = [w.strip() for w in args.only.split(",") if w.strip()]
        cases = [c for c in cases if any(c["_file"].startswith(w) for w in wanted)]
    if args.agent in ("reader", "ask"):
        result = (main_reader if args.agent == "reader" else main_ask)(args, cases)
        print(json.dumps(result, indent=2))
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        failed = [k for k, v in result.items() if v < baseline.get(k, 0.0)]
        if failed:
            print(f"Accuracy dropped below baseline: {', '.join(failed)}")
            return 1
        return 0

    from app.gateway import GatewayError, ModelGateway

    gateway = ModelGateway()
    totals: dict[str, list[float]] = {}
    report, skipped = [], []
    for case in cases:
        try:
            got = predict(case, gateway)
        except (GatewayError, ValueError) as err:
            # A provider limit or outage says nothing about Daftar: list it to run again.
            print(f"{case['_file']}: SKIPPED ({type(err).__name__})")
            skipped.append(case["_file"])
            continue
        scores = score(case, got)
        misses = scores.pop("_misses")
        shown = ", ".join(f"{k.split('_')[0]} {v:.0%}" for k, v in scores.items() if v is not None)
        print(f"{case['_file']}: {shown}")
        for m in misses:
            print(f"    {m}")
        for key, value in scores.items():
            if value is not None:
                totals.setdefault(key, []).append(value)
        report.append({"case": case["_file"], "category": case["category"], **scores,
                       "misses": misses})  # fmt: skip
        _save(args.report, report)
        time.sleep(args.pause)

    result = {key: sum(vals) / len(vals) for key, vals in totals.items()}
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    print(json.dumps(result, indent=2))
    if skipped:
        print(f"Skipped (provider limits), run again with --only: {','.join(skipped)}")

    failed = [k for k, v in result.items() if v < baseline.get(k, 0.0)]
    if failed:
        print(f"Accuracy dropped below baseline: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
