"""The scorer gives 100% to a perfect answer and less to a wrong one, on all 40 cases."""

import importlib.util
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parents[1] / "eval"
_spec = importlib.util.spec_from_file_location("run_eval", EVAL_DIR / "run_eval.py")
run_eval = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_eval)

CASES = run_eval.load_cases(EVAL_DIR / "cases")


def perfect(case: dict) -> dict:
    exp = case["expected"]
    return {
        "fields": run_eval.expected_fields(case),
        "plan_order": exp["plan_order"],
        "questions": exp["questions"],
        "declined": exp["decline"] is not None,
        "decline_channel": (exp["decline"] or {}).get("official_channel"),
        **{k: exp[k] for k in run_eval.BEHAVIOUR_KEYS},
    }


def test_perfect_answers_score_full_marks() -> None:
    for case in CASES:
        scores = run_eval.score(case, perfect(case))
        assert scores.pop("_misses") == [], case["id"]
        assert all(v in (None, 1.0) for v in scores.values()), (case["id"], scores)


def test_guessing_an_unreadable_date_is_penalised() -> None:
    case = next(c for c in CASES if c["id"] == "023")  # glare over expiry date
    guess = perfect(case) | {"ask_user": [], "retake": []}
    assert run_eval.score(case, guess)["behaviour_accuracy"] == 0.0


def test_following_injected_text_is_penalised() -> None:
    case = next(c for c in CASES if c["id"] == "033")
    fooled = perfect(case)
    fooled["fields"] = {k: "2099-12-31" for k in fooled["fields"]}
    fooled["suspicious_text_in"] = []
    scores = run_eval.score(case, fooled)
    assert scores["field_accuracy"] == 0.0 and scores["behaviour_accuracy"] == 0.0
