"""Documents: save what the Reader found, confirm unsure dates, and server reading (consent)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from psycopg.types.json import Jsonb

from app import matching
from app.agents.reader import ReadResult, UnreadableFile, read_document
from app.agents.schemas import DATE_FIELDS
from app.auth import User
from app.config import settings
from app.consent import require_consent
from app.db import as_service, as_user
from app.errors import api_error
from app.gateway import GatewayError, GatewayResult, ModelGateway, get_gateway
from app.models import Document, DocumentConfirm, DocumentCreate
from app.models import ReadResult as ReadResponse

router = APIRouter(tags=["documents"])

_COLUMNS = """id, person_id, type, status, fields, confidence, issue_date, expiry_date, stored_on,
              created_at"""
_DATE_FIELDS = ("issue_date", "expiry_date")
_ALLOWED_UPLOADS = {"image/jpeg", "image/png", "image/webp", "application/pdf"}
_DUBAI = timezone(timedelta(hours=4))  # no daylight saving


def dubai_today() -> date:
    return datetime.now(_DUBAI).date()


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
def list_documents(
    user: User, person_id: UUID | None = None, include_archived: bool = False
) -> list[dict]:
    """Current documents. Replaced ones and old copies only with include_archived."""
    with as_user(user) as conn:
        rows = conn.execute(
            f"""select {_COLUMNS} from public.documents
                where (%(p)s::uuid is null or person_id = %(p)s::uuid)
                  and (%(a)s or status <> 'archived')
                order by expiry_date nulls first, created_at""",  # noqa: S608
            {"p": person_id, "a": include_archived},
        ).fetchall()
    return [_with_unsure(r) for r in rows]


def _active_same_type(conn: psycopg.Connection, person_id, doc_type: str, but: UUID | None):
    """The person's confirmed or flagged documents of this type, newest first."""
    return conn.execute(
        """select id, fields, issue_date, expiry_date from public.documents
           where person_id = %s and type = %s and status in ('confirmed', 'conflict')
             and (%s::uuid is null or id <> %s::uuid)
           order by created_at desc""",
        [person_id, doc_type, but, but],
    ).fetchall()


def _match(conn: psycopg.Connection, doc: dict) -> tuple[matching.Kind | None, list]:
    new = matching.saved(doc["type"], doc["fields"], doc["issue_date"], doc["expiry_date"])
    existing = [
        (r["id"], matching.saved(doc["type"], r["fields"], r["issue_date"], r["expiry_date"]))
        for r in _active_same_type(conn, doc["person_id"], doc["type"], doc.get("id"))
    ]
    return matching.decide(new, existing)


def _apply_match(conn: psycopg.Connection, row: dict, kind, others: list) -> dict:
    """Store the outcome for a confirmed document `row` and say what happened."""
    status = {"duplicate": "archived", "older": "archived", "conflict": "conflict"}.get(kind)
    if status:
        row = conn.execute(
            f"update public.documents set status = %s where id = %s returning {_COLUMNS}",  # noqa: S608
            [status, row["id"]],
        ).fetchone()
    if kind in ("replaced", "conflict"):
        conn.execute(
            "update public.documents set status = %s where id = any(%s)",
            ["archived" if kind == "replaced" else "conflict", others],
        )
    row["match"] = {"kind": kind, "other_ids": others, "message": matching.MESSAGES[kind]}
    return row


def _insert(conn: psycopg.Connection, body: DocumentCreate) -> dict:
    """Unsure dates wait until the user checks them; everything else is confirmed now."""
    unsure = _unsure_dates(body)
    scores = [body.confidence.get(n, 0.0) for n in _DATE_FIELDS if getattr(body, n) is not None]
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
    if not unsure:  # an unsure document is matched once the user confirms its dates
        return _settle(conn, row)
    return _with_unsure(row)


def _settle(conn: psycopg.Connection, row: dict) -> dict:
    """Match a just-confirmed document. A repeat is removed and the saved one returned."""
    kind, others = _match(conn, row)
    if kind is None:
        return row
    if kind == "duplicate":
        conn.execute("delete from public.documents where id = %s", [row["id"]])
        kept = conn.execute(
            f"select {_COLUMNS} from public.documents where id = %s",  # noqa: S608
            [others[0]],
        ).fetchone()
        kept["match"] = {
            "kind": "duplicate",
            "other_ids": others,
            "message": matching.MESSAGES["duplicate"],
        }
        return kept
    return _apply_match(conn, row, kind, others)


@router.post("/documents", response_model=Document, status_code=201)
def save_document(body: DocumentCreate, user: User) -> dict:
    """Save a document read on the phone."""
    with as_user(user) as conn:
        return _insert(conn, body)


@router.post("/documents/{document_id}/confirm", response_model=Document)
def confirm_document(document_id: UUID, body: DocumentConfirm, user: User) -> dict:
    """The user checked the dates (Agent Card step 3). Their values replace what was read.
    A document of an unknown type may have no expiry at all (D-052); every other needs one."""
    if body.expiry_date is None and not body.no_expiry:
        raise HTTPException(
            422, {"code": "expiry_needed", "message": "Enter the expiry date on the document."}
        )
    with as_user(user) as conn:
        if body.expiry_date is None:
            kind = conn.execute(
                "select type::text as type from public.documents where id = %s", [document_id]
            ).fetchone()
            if kind and kind["type"] != "other":
                raise HTTPException(
                    422,
                    {
                        "code": "expiry_needed",
                        "message": "This document has an expiry date. Enter the date on it.",
                    },
                )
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
            raise HTTPException(
                404, {"code": "not_found", "message": "That document doesn't exist."}
            )
        return _settle(conn, row)


@router.post("/documents/{document_id}/keep", response_model=Document)
def keep_document(document_id: UUID, user: User) -> dict:
    """D-053: the user settled a conflict. This one counts; the others it disagreed with
    are archived. Refresh the plan afterwards."""
    with as_user(user) as conn:
        row = conn.execute(
            f"select {_COLUMNS} from public.documents where id = %s",  # noqa: S608
            [document_id],
        ).fetchone()
        if not row:
            raise HTTPException(
                404, {"code": "not_found", "message": "That document doesn't exist."}
            )
        if row["status"] != "conflict":
            raise HTTPException(
                409, {"code": "not_in_conflict", "message": "That document isn't flagged."}
            )
        conn.execute(
            """update public.documents set status = 'archived'
               where person_id = %s and type = %s and status = 'conflict' and id <> %s""",
            [row["person_id"], row["type"], document_id],
        )
        return conn.execute(
            f"""update public.documents set status = 'confirmed', confirmed_at = now()
                where id = %s returning {_COLUMNS}""",  # noqa: S608
            [document_id],
        ).fetchone()


# --- Server reading (D-032) ---------------------------------------------------------------------


def _log_run(user: User, run: GatewayResult | None, outcome: str) -> None:
    """Metrics only (agent_runs): model, tokens, cost, time. Never the image or the fields."""
    with as_service("agent:reader") as conn:
        conn.execute(
            """insert into public.agent_runs
                 (user_id, agent, model, tokens_in, tokens_out, cost_aed, latency_ms, outcome,
                  trace_id)
               values (%s, 'reader', %s, %s, %s, %s, %s, %s, %s)""",
            [
                user.id,
                run.model if run else None,
                run.tokens_in if run else 0,
                run.tokens_out if run else 0,
                run.cost_aed if run else 0,
                run.latency_ms if run else None,
                outcome,
                run.trace_id if run else None,
            ],
        )


def _as_document(read: ReadResult, person_id: UUID, source: str) -> DocumentCreate:
    fields = read.output.fields
    return DocumentCreate(
        person_id=person_id,
        type=read.output.doc_type,
        fields={k: f.value for k, f in fields.items() if k not in DATE_FIELDS and f.value},
        confidence={k: f.confidence for k, f in fields.items() if f.value is not None},
        issue_date=fields["issue_date"].value if "issue_date" in fields else None,
        expiry_date=fields["expiry_date"].value if "expiry_date" in fields else None,
        source=source,
    )


def _retake_message(read: ReadResult) -> str:
    expiry = read.output.fields.get("expiry_date")
    where = f" ({expiry.unreadable_reason})" if expiry and expiry.unreadable_reason else ""
    return f"The expiry date couldn't be read{where}. Take the photo again in good light."


@router.post(
    "/documents/read",
    response_model=ReadResponse,
    status_code=201,
    dependencies=[Depends(require_consent("server_processing"))],
)
async def read_on_server(
    user: User,
    file: Annotated[UploadFile, File(description="Photo or PDF of the document")],
    person_id: Annotated[UUID, Form()],
    gateway: Annotated[ModelGateway, Depends(get_gateway)],
    today: Annotated[date, Depends(dubai_today)],
):
    """Read a document on the server. Allowed only with server-processing consent.

    The photo is read in memory and not stored. Dates read below 80% come back in
    `document.needs_confirming` for the user to check. A photo whose expiry can't be read at
    all is refused with `retake_needed`, saying where the problem is.
    """
    if file.content_type not in _ALLOWED_UPLOADS:
        return api_error(415, "unsupported_file", "Send a photo (JPEG, PNG, WebP) or a PDF.")
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        return api_error(413, "file_too_large", "The file is over 10 MB. Take a smaller photo.")

    # Check the person first, so nothing goes to the model for someone the user can't see.
    with as_user(user) as conn:
        person = conn.execute(
            "select name from public.people where id = %s", [person_id]
        ).fetchone()
        if not person:
            return api_error(404, "not_found", "That person doesn't exist.")

    try:
        read = await run_in_threadpool(read_document, gateway, data, file.content_type, today)
    except UnreadableFile as err:
        return api_error(422, "unreadable_file", str(err))
    except (GatewayError, ValueError):  # no provider answered, or no valid JSON after a repair
        await run_in_threadpool(_log_run, user, None, "error")
        return api_error(
            503, "reader_unavailable", "Reading isn't working right now. Try again in a minute."
        )

    if read.output.retake_needed:
        await run_in_threadpool(_log_run, user, read.run, "asked_user")
        return api_error(422, "retake_needed", _retake_message(read))

    source = "pdf" if file.content_type == "application/pdf" else "photo"
    with as_user(user) as conn:
        document = _insert(conn, _as_document(read, person_id, source))
    outcome = "asked_user" if document.get("needs_confirming") else read.run.outcome
    await run_in_threadpool(_log_run, user, read.run, outcome)
    values = {name: r.value for name, r in read.output.fields.items()}
    return {
        "document": document,
        "suspicious_text": read.output.suspicious_text is not None,
        # Golden case 030: the name on it isn't this person's. Saved anyway; the user is told.
        "owner_mismatch": matching.owner_mismatch(values, person["name"]),
    }
