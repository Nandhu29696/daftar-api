"""Request and response shapes for the HTTP API."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.agents.schemas import DocType

Relation = Literal["self", "spouse", "child", "parent", "domestic_worker", "other"]


AutoKind = Literal["reminder", "checklist", "calendar_event"]


class Me(BaseModel):
    id: UUID
    language: Literal["en", "ar"]
    consent_server_processing: bool
    consent_family_data: bool
    consent_updated_at: datetime | None
    # E-020: action kinds that go ahead without asking. Never draft_message.
    auto_approve: list[AutoKind] = []


class MeUpdate(BaseModel):
    language: Literal["en", "ar"] | None = None
    consent_server_processing: bool | None = None
    consent_family_data: bool | None = None
    auto_approve: list[AutoKind] | None = None


class Person(BaseModel):
    id: UUID
    name: str
    relation: Relation


class PersonCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    relation: Relation


class Match(BaseModel):
    """D-053: how a new document relates to one already saved for the same person."""

    kind: Literal["duplicate", "replaced", "older", "conflict"]
    other_ids: list[UUID] = Field(description="The saved document(s) it was matched with")
    message: str


class Document(BaseModel):
    id: UUID
    person_id: UUID
    type: DocType
    status: Literal["needs_confirmation", "confirmed", "conflict", "archived"]
    fields: dict[str, Any]
    confidence: dict[str, float]
    issue_date: date | None
    expiry_date: date | None
    stored_on: Literal["device", "server"]
    needs_confirming: list[str] = Field(
        default_factory=list, description="Dates the user must confirm (read below 80%)"
    )
    created_at: datetime
    match: Match | None = Field(
        default=None, description="Set when this document repeats, renews or disagrees with one"
    )


class DocumentCreate(BaseModel):
    """What the on-device Reader produced. Field values only; dates as YYYY-MM-DD."""

    person_id: UUID
    type: DocType
    fields: dict[str, Any] = {}
    confidence: dict[str, float] = {}
    issue_date: date | None = None
    expiry_date: date | None = None
    source: Literal["photo", "pdf", "email", "sample"] = "photo"


class ReadResult(BaseModel):
    """What server reading found. Unsure dates are listed in `document.needs_confirming`."""

    document: Document
    suspicious_text: bool = Field(
        description="The document had text aimed at an AI. It was ignored, never followed."
    )
    owner_mismatch: bool = Field(
        False, description="The name on the document doesn't match the person it was added to."
    )


class DocumentConfirm(BaseModel):
    issue_date: date | None = None
    expiry_date: date | None = None
    # D-052: only for type "other": the user says the document has no expiry date at all.
    no_expiry: bool = False


class Action(BaseModel):
    id: UUID
    step_order: int
    kind: Literal["calendar_event", "checklist", "draft_message", "reminder"]
    title: str
    payload: dict[str, Any]
    status: Literal["proposed", "approved", "rejected", "done", "failed"]
    approved_at: datetime | None
    rejected_at: datetime | None


class Plan(BaseModel):
    id: UUID
    status: Literal["draft", "proposed", "approved", "superseded"]
    summary: str | None
    created_at: datetime
    actions: list[Action]
