"""Judge account with labelled sample documents (D-049).

    python -m app.judge            # create or reset the judge account (idempotent)

Judges sign in with JUDGE_EMAIL / JUDGE_PASSWORD (in .env.uat, never in git). Every run puts the
account back to a known state:
- password reset to JUDGE_PASSWORD; any authenticator app a judge added is removed, so one judge
  can't lock out the next;
- people, documents, plans and phones replaced with the fictional Rahman family. Every value is
  labelled "(sample)" or SAMPLE, and dates are relative to today so the plan is always live;
- a fresh plan from the Planner (model wording, or code wording if the model is down).

The account is marked users.is_judge_account; DELETE /me refuses it. The Watcher's daily loop
runs this first, so each day starts clean.
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta

from app.config import settings
from app.db import as_service

log = logging.getLogger("daftar.judge")

# Fictional people from eval/fixtures/catalog.py and the design canvas.
FAMILY = [
    ("self", "Aisha Rahman (sample)"),
    ("child", "Yusuf Rahman (sample)"),
    ("child", "Mariam Rahman (sample)"),
]


def sample_documents(today: date) -> list[dict]:
    """(person index, type, issue offset, expiry offset in days, fields). Offsets from today."""

    def doc(person: int, doc_type: str, expiry_in: int, years: int, fields: dict) -> dict:
        expiry = today + timedelta(days=expiry_in)
        return {
            "person": person,
            "type": doc_type,
            "issue_date": expiry - timedelta(days=365 * years),
            "expiry_date": expiry,
            "fields": fields,
        }

    return [
        doc(
            0,
            "residence_visa",
            45,
            2,
            {
                "file_number": "201/2025/0000101",
                "sponsor": "Falcon Bay Trading LLC (sample)",
                "profession": "Accountant",
                "name_en": "Aisha Rahman (sample)",
            },
        ),
        doc(
            0,
            "emirates_id",
            50,
            3,
            {
                "id_number": "784-1991-0000101-1",
                "name_en": "Aisha Rahman (sample)",
                "name_ar": "عائشة رحمن (عينة)",
                "nationality": "Pakistan",
            },
        ),
        doc(
            0,
            "passport",
            1250,
            10,
            {
                "passport_number": "SP0000101",
                "name_en": "Aisha Rahman (sample)",
                "nationality": "Pakistan",
            },
        ),
        doc(
            0,
            "health_insurance",
            210,
            1,
            {
                "policy_number": "SMP-INS-000101",
                "member_name": "Aisha Rahman (sample)",
                "insurer": "Gulf Shield Insurance (sample)",
            },
        ),
        doc(
            0,
            "tenancy_contract",
            120,
            1,
            {
                "contract_number": "EJ-SAMPLE-0101",
                "landlord": "Marina Heights Properties (sample)",
                "property": "Apt 1204, Sample Tower, Dubai Marina",
            },
        ),
        doc(
            1,
            "health_insurance",
            14,
            1,
            {
                "policy_number": "SMP-INS-000102",
                "member_name": "Yusuf Rahman (sample)",
                "insurer": "Gulf Shield Insurance (sample)",
            },
        ),
        doc(
            1,
            "passport",
            900,
            5,
            {
                "passport_number": "SP0000102",
                "name_en": "Yusuf Rahman (sample)",
                "nationality": "Pakistan",
            },
        ),
        doc(
            2,
            "passport",
            1600,
            5,
            {
                "passport_number": "SP0000103",
                "name_en": "Mariam Rahman (sample)",
                "nationality": "Pakistan",
            },
        ),
        doc(
            2,
            "health_insurance",
            270,
            1,
            {
                "policy_number": "SMP-INS-000103",
                "member_name": "Mariam Rahman (sample)",
                "insurer": "Gulf Shield Insurance (sample)",
            },
        ),
    ]


def replace_with_family(conn, user_id: str, documents: list[dict]) -> None:
    """Replaces the account's people, documents, plans and phones with the sample family.
    A document may carry "status" and "confidence" (default: confirmed, read at 100%)."""
    conn.execute("delete from public.plans where user_id = %s", [user_id])
    conn.execute("delete from public.device_tokens where user_id = %s", [user_id])
    conn.execute("delete from public.people where owner_user_id = %s", [user_id])
    people = [
        conn.execute(
            """insert into public.people (owner_user_id, name, relation)
               values (%s, %s, %s) returning id""",
            [user_id, name, relation],
        ).fetchone()["id"]
        for relation, name in FAMILY
    ]
    for d in documents:
        conn.execute(
            """insert into public.documents
                 (person_id, type, fields, confidence, issue_date, expiry_date, status, source)
               values (%s, %s, %s, %s, %s, %s, %s, 'sample')""",
            [
                people[d["person"]],
                d["type"],
                json.dumps(d["fields"], ensure_ascii=False),
                json.dumps(d.get("confidence", {"issue_date": 1.0, "expiry_date": 1.0})),
                d["issue_date"],
                d["expiry_date"],
                d.get("status", "confirmed"),
            ],
        )


def _ensure_account(conn, email: str, password: str) -> str:
    """Creates the sign-in account if missing; always resets its password and removes MFA."""
    row = conn.execute("select id from auth.users where email = %s", [email]).fetchone()
    if row is None:
        user_id = conn.execute(
            """insert into auth.users
                 (instance_id, id, aud, role, email, encrypted_password, email_confirmed_at,
                  raw_app_meta_data, raw_user_meta_data, created_at, updated_at,
                  confirmation_token, recovery_token, email_change_token_new, email_change)
               values ('00000000-0000-0000-0000-000000000000', gen_random_uuid(),
                       'authenticated', 'authenticated', %s,
                       extensions.crypt(%s, extensions.gen_salt('bf')), now(),
                       '{"provider": "email", "providers": ["email"]}',
                       %s, now(), now(), '', '', '', '')
               returning id""",
            [email, password, json.dumps({"name": FAMILY[0][1]})],
        ).fetchone()["id"]
        conn.execute(
            """insert into auth.identities
                 (id, user_id, provider_id, identity_data, provider, last_sign_in_at,
                  created_at, updated_at)
               values (gen_random_uuid(), %s, %s, %s, 'email', now(), now(), now())""",
            [
                user_id,
                str(user_id),
                json.dumps({"sub": str(user_id), "email": email, "email_verified": True}),
            ],
        )
    else:
        user_id = row["id"]
        conn.execute(
            """update auth.users
               set encrypted_password = extensions.crypt(%s, extensions.gen_salt('bf')),
                   email_confirmed_at = coalesce(email_confirmed_at, now()), updated_at = now()
               where id = %s""",
            [password, user_id],
        )
    conn.execute("delete from auth.mfa_factors where user_id = %s", [user_id])
    return str(user_id)


def reset_judge(today: date | None = None, *, gateway=None, plan: bool = True) -> str:
    """Creates or resets the judge account. Returns its user id."""
    from app.agents.watcher import today_in_dubai

    email, password = settings.judge_email, settings.judge_password
    if not email or len(password) < 12:
        raise RuntimeError("Set JUDGE_EMAIL and JUDGE_PASSWORD (12+ characters) in the settings")
    today = today or today_in_dubai()

    with as_service("system:judge_reset") as conn:
        user_id = _ensure_account(conn, email, password)
        # The sign-up trigger made the users row and a "self" person on first creation.
        conn.execute(
            """insert into public.users (id) values (%s) on conflict (id) do nothing""",
            [user_id],
        )
        conn.execute(
            """update public.users
               set is_judge_account = true, language = 'en',
                   consent_server_processing = false, consent_family_data = true,
                   consent_updated_at = now()
               where id = %s""",
            [user_id],
        )
        replace_with_family(conn, user_id, sample_documents(today))

    if plan:
        from app.agents.planner import plan_for_user

        plan_for_user(user_id, today, gateway=gateway, force=True)
    log.info("judge account ready")
    return user_id


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    reset_judge()
    print(f"Judge account ready: {settings.judge_email} (password in JUDGE_PASSWORD)")
