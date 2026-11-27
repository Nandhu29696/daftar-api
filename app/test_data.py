"""Test account with sample data for manual testing (28 Nov).

    python -m app.test_data        # create or reset TEST_USER_EMAIL with the sample family

Same fictional Rahman family as the judge account (app/judge.py), plus cases that exercise the
newer screens:
- Yusuf's Emirates ID read with 62% confidence on its expiry: opens "Check one date" (D-042);
- Mariam's health insurance expired 10 days ago: overdue wording and a red pill.

Unlike the judge account it is a normal account: "Delete all my data" works on it (run this
again to bring it back). Credentials: TEST_USER_EMAIL / TEST_USER_PASSWORD in .env / .env.uat.
"""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from pathlib import Path

from app.config import ENV_FILE
from app.db import as_service
from app.judge import FAMILY, _ensure_account, replace_with_family, sample_documents

log = logging.getLogger("daftar.test_data")


def _setting(key: str) -> str:
    """Read from the settings file (these two keys aren't API settings)."""
    text = Path(ENV_FILE).read_text(encoding="utf-8") if Path(ENV_FILE).exists() else ""
    m = re.search(rf"^{key}=(.*)$", text, re.M)
    return m.group(1).strip().strip('"') if m else ""


def test_documents(today: date) -> list[dict]:
    docs = [
        d
        for d in sample_documents(today)
        if not (d["person"] == 2 and d["type"] == "health_insurance")
    ]
    docs.append(
        {
            "person": 1,
            "type": "emirates_id",
            "issue_date": today - timedelta(days=3 * 365 - 40),
            "expiry_date": today + timedelta(days=40),
            "fields": {
                "id_number": "784-2015-0000102-2",
                "name_en": FAMILY[1][1],
                "nationality": "Pakistan",
            },
            "status": "needs_confirmation",
            "confidence": {"issue_date": 0.96, "expiry_date": 0.62},
        }
    )
    docs.append(
        {
            "person": 2,
            "type": "health_insurance",
            "issue_date": today - timedelta(days=375),
            "expiry_date": today - timedelta(days=10),
            "fields": {
                "policy_number": "SMP-INS-000103",
                "member_name": FAMILY[2][1],
                "insurer": "Gulf Shield Insurance (sample)",
            },
        }
    )
    return docs


def reset_test_account(today: date | None = None, *, gateway=None, plan: bool = True) -> str:
    from app.agents.watcher import today_in_dubai

    email, password = _setting("TEST_USER_EMAIL"), _setting("TEST_USER_PASSWORD")
    if not email or len(password) < 8:
        raise RuntimeError(f"Set TEST_USER_EMAIL and TEST_USER_PASSWORD in {ENV_FILE}")
    today = today or today_in_dubai()
    with as_service("system:test_data") as conn:
        user_id = _ensure_account(conn, email, password)
        conn.execute(
            "insert into public.users (id) values (%s) on conflict (id) do nothing", [user_id]
        )
        conn.execute(
            """update public.users set is_judge_account = false, language = 'en',
                   consent_family_data = true, consent_server_processing = true,
                   consent_updated_at = now()
               where id = %s""",
            [user_id],
        )
        replace_with_family(conn, user_id, test_documents(today))
    if plan:
        from app.agents.planner import plan_for_user

        plan_for_user(user_id, today, gateway=gateway, force=True)
    return user_id


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    reset_test_account()
    print(f"Test account ready: {_setting('TEST_USER_EMAIL')} (password in TEST_USER_PASSWORD)")
