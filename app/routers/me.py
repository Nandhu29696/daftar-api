"""The signed-in user's settings and privacy choices."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, HTTPException, Response

from app.auth import User
from app.config import settings
from app.db import as_service, as_user
from app.models import Me, MeUpdate

router = APIRouter(tags=["me"])

_ME = """select id, language, consent_server_processing, consent_family_data, consent_updated_at,
                 auto_approve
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
    if "auto_approve" in changes:
        changes["auto_approve"] = sorted(set(changes["auto_approve"]))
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

    1. Uploaded files in the private bucket (Storage API; needs the service-role key).
    2. All rows: delete_my_data() runs as the user, so RLS and the D-044 aal2 rule apply, and
       records one "delete_all" audit entry (no contents) as evidence.
    3. The sign-in account itself (auth.users: email, password hash, Google link, MFA
       factors, sessions), so the email can't sign in again and is free to register anew.

    Files go first: if they can't be removed, nothing else is, and the user can try again.
    """
    with as_user(user) as conn:
        judge = conn.execute(
            "select is_judge_account from public.users where id = %s", [user.id]
        ).fetchone()
    if judge and judge["is_judge_account"]:
        raise HTTPException(
            403,
            {
                "code": "judge_account",
                "message": "The judge account can't be deleted. Its sample data resets daily.",
            },
        )
    files = _user_files(user.id)
    if files:
        _delete_files(files)
    with as_user(user) as conn:
        conn.execute("select public.delete_my_data()")
    with as_service("user:delete_account") as conn:
        conn.execute("delete from auth.users where id = %s", [user.id])
    return Response(status_code=204)


def _user_files(user_id: str) -> list[str]:
    with as_service("user:delete_account") as conn:
        rows = conn.execute(
            """select name from storage.objects
               where bucket_id = 'documents' and (storage.foldername(name))[1] = %s""",
            [user_id],
        ).fetchall()
    return [r["name"] for r in rows]


def _delete_files(paths: list[str]) -> None:
    """Storage rows can't be deleted with SQL (Supabase blocks it), so use the Storage API."""
    if not settings.supabase_service_role_key:
        raise HTTPException(
            503,
            {
                "code": "delete_unavailable",
                "message": "Your files can't be deleted right now, so nothing was deleted. "
                "Try again later.",
            },
        )
    key = settings.supabase_service_role_key
    r = httpx.request(
        "DELETE",
        f"{settings.supabase_url}/storage/v1/object/documents",
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        json={"prefixes": paths},
        timeout=20,
    )
    if r.status_code >= 300:
        raise HTTPException(
            502,
            {
                "code": "delete_failed",
                "message": "Your files couldn't be deleted, so nothing was deleted. Try again.",
            },
        )
