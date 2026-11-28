"""E-012: the form pack for one renewal, filled from the person's own confirmed documents."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException

from app import forms
from app.agents.schemas import DocType
from app.auth import User
from app.db import as_user

router = APIRouter(tags=["forms"])


@router.get("/documents/{document_id}/form-pack")
def form_pack(document_id: UUID, user: User) -> dict[str, Any]:
    """What the official renewal form for this document asks for, ready to copy; the link to
    the official service; what to have ready; and a call script where a call is needed."""
    with as_user(user) as conn:
        doc = conn.execute(
            """select d.person_id, d.type::text as type, p.name
                 from public.documents d join public.people p on p.id = d.person_id
                where d.id = %s""",
            [document_id],
        ).fetchone()
        if not doc:
            raise HTTPException(
                404, {"code": "not_found", "message": "That document doesn't exist."}
            )
        docs = conn.execute(
            """select type::text as type, fields, issue_date, expiry_date
                 from public.documents where person_id = %s and status = 'confirmed'""",
            [doc["person_id"]],
        ).fetchall()
    pack = forms.build(DocType(doc["type"]), docs, doc["name"])
    if pack is None:
        raise HTTPException(
            404, {"code": "no_form", "message": "There is no official form for this document."}
        )
    return pack
