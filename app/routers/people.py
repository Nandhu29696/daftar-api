"""The user and their family members. Adding family needs consent (checked by RLS too)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.auth import User
from app.consent import require_consent
from app.db import as_user
from app.models import Person, PersonCreate

router = APIRouter(tags=["people"])


@router.get("/people", response_model=list[Person])
def list_people(user: User) -> list[dict]:
    with as_user(user) as conn:
        return conn.execute(
            "select id, name, relation from public.people order by relation <> 'self', created_at"
        ).fetchall()


@router.post(
    "/people",
    response_model=Person,
    status_code=201,
    dependencies=[Depends(require_consent("family_data"))],
)
def add_person(body: PersonCreate, user: User) -> dict:
    with as_user(user) as conn:
        return conn.execute(
            """insert into public.people (owner_user_id, name, relation)
               values (%s, %s, %s) returning id, name, relation""",
            [user.id, body.name, body.relation],
        ).fetchone()
