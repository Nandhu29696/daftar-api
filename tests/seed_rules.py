"""Rules as in supabase/seed.sql (dependencies verified 25 Nov, D-024). Keep the two in sync."""

from app.agents.schemas import DocType, Rule

SEED_RULES = [
    Rule(doc_type=DocType.PASSPORT, renew_window_days=180, min_validity_days=180, verified=True),
    Rule(doc_type=DocType.HEALTH_INSURANCE, renew_window_days=30, verified=True),
    Rule(
        doc_type=DocType.RESIDENCE_VISA,
        depends_on=[DocType.PASSPORT, DocType.HEALTH_INSURANCE],
        renew_window_days=30,
        verified=True,
    ),
    Rule(
        doc_type=DocType.EMIRATES_ID,
        depends_on=[DocType.RESIDENCE_VISA],
        renew_window_days=30,
        verified=True,
    ),
    Rule(
        doc_type=DocType.TENANCY_CONTRACT,
        depends_on=[DocType.EMIRATES_ID],
        renew_window_days=90,
        emirate="DXB",
        verified=True,
    ),
]
