"""Consent checks (Agent Card approval points), enforced before work starts (D-030).

The database also refuses server storage and family members without consent (RLS). Checking
here first gives the app a clear `consent_required` answer it can turn into a consent screen,
and stops a document from reaching the model gateway at all without consent.
"""

from __future__ import annotations

from typing import Literal

from fastapi import HTTPException

from app.auth import User
from app.db import as_user

Consent = Literal["server_processing", "family_data"]

_MESSAGES = {
    "server_processing": (
        "Reading this document on our server needs your permission first. "
        "Turn on server reading in Privacy settings, or read it on your phone instead."
    ),
    "family_data": (
        "Adding family members needs your permission first. Turn it on in Privacy settings."
    ),
}


def require_consent(kind: Consent):
    def dependency(user: User) -> User:
        with as_user(user) as conn:
            row = conn.execute(f"select consent_{kind} as ok from public.users").fetchone()  # noqa: S608
        if not row or not row["ok"]:
            raise HTTPException(
                status_code=403,
                detail={"code": "consent_required", "consent": kind, "message": _MESSAGES[kind]},
            )
        return user

    return dependency
