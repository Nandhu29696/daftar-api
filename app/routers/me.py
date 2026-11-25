"""The signed-in user's settings and privacy choices."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response

from app.auth import User
from app.db import as_user
from app.models import Me, MeUpdate

router = APIRouter(tags=["me"])

_ME = """select id, language, consent_server_processing, consent_family_data, consent_updated_at
          from public.users where id = %s"""


def _not_found() -> HTTPException:
    return HTTPException(404, {"code": "no_profile", "message": "Your profile was not found."})


@router.get("/me", response_model=Me)
def get_me(user: User) -> dict:
    with as_user(user) as conn:
        row = conn.execute(_ME, [user.id]).fetchone()
    if not row:
        raise _not_found()
    return row


@router.patch("/me", response_model=Me)
def update_me(body: MeUpdate, user: User) -> dict:
    changes = body.model_dump(exclude_none=True)
    with as_user(user) as conn:
        if changes:
            columns = list(changes)  # only names from MeUpdate's fixed fields
            sets = ", ".join(f"{c} = %s" for c in columns)
            if any(c.startswith("consent_") for c in columns):
                sets += ", consent_updated_at = now()"
            conn.execute(
                f"update public.users set {sets} where id = %s",  # noqa: S608
                [*changes.values(), user.id],
            )
        row = conn.execute(_ME, [user.id]).fetchone()
    if not row:
        raise _not_found()
    return row


@router.delete("/me", status_code=204)
def delete_me(user: User) -> Response:
    """One-tap delete of everything Daftar holds about the user and their family (D-016).

    Uploaded files and the sign-in account are removed by the backend in D-016.
    """
    with as_user(user) as conn:
        conn.execute("select public.delete_my_data()")
    return Response(status_code=204)
