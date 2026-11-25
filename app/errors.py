"""Turn database refusals into plain answers for the app.

Errors explain what went wrong and what to do, and never echo SQL or row contents.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg import errors as pg


def api_error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message}})


# Check constraints from supabase/migrations, by name, with what the user should do.
_CHECKS = {
    "confirmed_needs_expiry": "A document can only be confirmed once its expiry date is set.",
    "server_needs_path": "A document stored on the server needs its uploaded file.",
    "approved_has_time": "An action needs your approval before it can run.",
    "done_has_time": "An action can only be marked done once it has run.",
    "rejected_has_time": "A rejected action needs the time it was rejected.",
    "window_before_due": "The renewal window must start before the due date.",
}


def install(app: FastAPI) -> None:
    @app.exception_handler(pg.InsufficientPrivilege)
    async def _forbidden(_: Request, exc: pg.InsufficientPrivilege) -> JSONResponse:
        return api_error(
            403,
            "not_allowed",
            "You can't do that. It may need your consent, or the item belongs to someone else.",
        )

    @app.exception_handler(pg.CheckViolation)
    async def _check(_: Request, exc: pg.CheckViolation) -> JSONResponse:
        name = getattr(exc.diag, "constraint_name", None) or ""
        return api_error(422, name or "invalid", _CHECKS.get(name, "Some details are not valid."))

    @app.exception_handler(pg.ForeignKeyViolation)
    async def _missing(_: Request, exc: pg.ForeignKeyViolation) -> JSONResponse:
        return api_error(404, "not_found", "That person or item doesn't exist.")

    @app.exception_handler(pg.UniqueViolation)
    async def _duplicate(_: Request, exc: pg.UniqueViolation) -> JSONResponse:
        return api_error(409, "duplicate", "That already exists.")

    @app.exception_handler(pg.InvalidTextRepresentation)
    async def _bad_id(_: Request, exc: pg.InvalidTextRepresentation) -> JSONResponse:
        return api_error(404, "not_found", "That person or item doesn't exist.")
