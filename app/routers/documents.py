"""Documents: save what the Reader found, confirm unsure dates, and server reading (consent)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from psycopg.types.json import Jsonb

from app.auth import User
from app.config import settings
from app.consent import require_consent
from app.db import as_user
from app.errors import api_error
from app.models import Document, DocumentConfirm, DocumentCreate

router = APIRouter(tags=["documents"])

_COLUMNS = """id, person_id, type, status, fields, confidence, issue_date, expiry_date, stored_on,
              created_at"""
_DATE_FIELDS = ("issue_date", "expiry_date")
_ALLOWED_UPLOADS = {"image/jpeg", "image/png", "image/heic", "image/webp", "application/pdf"}


def _unsure_dates(body: DocumentCreate) -> list[str]:
    """Dates the user must confirm: missing expiry, or read below the confidence threshold."""
    unsure = [
        name
        for name in _DATE_FIELDS
        if getattr(body, name) is not None
        and body.confidence.get(name, 0.0) < settings.confidence_threshold
    ]
    if body.expiry_date is None and "expiry_date" not in unsure:
        unsure.append("expiry_date")
    return unsure


def _with_unsure(row: dict) -> dict:
    if row["status"] == "needs_confirmation":
        row["needs_confirming"] = [
            n
            for n in _DATE_FIELDS
            if row[n] is None
            and n == "expiry_date"
            or (
                row[n] is not None and row["confidence"].get(n, 0.0) < settings.confidence_threshold
            )
        ]
    return row


@router.get("/documents", response_model=list[Document])
def list_documents(user: User, person_id: UUID | None = None) -> list[dict]:
    with as_user(user) as conn:
        rows = conn.execute(
            f"""select {_COLUMNS} from public.documents
                where (%(p)s::uuid is null or person_id = %(p)s::uuid)
                order by expiry_date nulls first, created_at""",  # noqa: S608
            {"p": person_id},
        ).fetchall()
    return [_with_unsure(r) for r in rows]


@router.post("/documents", response_model=Document, status_code=201)
def save_document(body: DocumentCreate, user: User) -> dict:
    """Save a document read on the phone. Unsure dates wait until the user checks them."""
    unsure = _unsure_dates(body)
    scores = [body.confidence.get(n, 0.0) for n in _DATE_FIELDS if getattr(body, n) is not None]
    with as_user(user) as conn:
        row = conn.execute(
            f"""insert into public.documents
                  (person_id, type, fields, confidence, min_confidence, issue_date, expiry_date,
                   status, source, stored_on, confirmed_at)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'device',
                        case when %s then now() end)
                returning {_COLUMNS}""",  # noqa: S608
            [
                body.person_id,
                body.type.value,
                Jsonb(body.fields),
                Jsonb(body.confidence),
                min(scores) if scores else None,
                body.issue_date,
                body.expiry_date,
                "needs_confirmation" if unsure else "confirmed",
                body.source,
                not unsure,
            ],
        ).fetchone()
    return _with_unsure(row)


@router.post("/documents/{document_id}/confirm", response_model=Document)
def confirm_document(document_id: UUID, body: DocumentConfirm, user: User) -> dict:
    """The user checked the dates (Agent Card step 3). Their values replace what was read."""
    with as_user(user) as conn:
        row = conn.execute(
            f"""update public.documents
                set expiry_date = %s,
                    issue_date = coalesce(%s, issue_date),
                    confidence = confidence || jsonb_build_object('expiry_date', 1.0)
                                 || case when %s::date is null then '{{}}'::jsonb
                                    else jsonb_build_object('issue_date', 1.0) end,
                    status = 'confirmed', confirmed_at = now()
                where id = %s
                returning {_COLUMNS}""",  # noqa: S608
            [body.expiry_date, body.issue_date, body.issue_date, document_id],
        ).fetchone()
    if not row:
        raise HTTPException(404, {"code": "not_found", "message": "That document doesn't exist."})
    return row


@router.post(
    "/documents/read",
    status_code=202,
    dependencies=[Depends(require_consent("server_processing"))],
)
async def read_on_server(
    user: User,
    file: Annotated[UploadFile, File(description="Photo or PDF of the document")],
    person_id: Annotated[UUID, Form()],
):
    """Read a document on the server. Allowed only with the user's server-processing consent.

    The Reader agent is connected in D-032; until then this validates the upload and answers 501.
    """
    if file.content_type not in _ALLOWED_UPLOADS:
        return api_error(415, "unsupported_file", "Send a photo (JPEG, PNG, HEIC, WebP) or a PDF.")
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        return api_error(413, "file_too_large", "The file is over 10 MB. Take a smaller photo.")
    return api_error(501, "reader_not_ready", "Server reading isn't available yet.")
