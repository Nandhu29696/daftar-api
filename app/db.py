"""Database access. User requests run under row-level security as the caller (D-030).

`as_user` opens a transaction, switches to the `authenticated` role and sets the caller's JWT
claims, exactly as Supabase's own API does. Every RLS policy in supabase/migrations then applies:
the API cannot read or change another user's rows even if its own code has a bug. A user with an
authenticator app enrolled must present an aal2 session (D-044), or gets code `mfa_required`.

`as_service` is for agents that must work across users (the Watcher's daily check, writing
plans and agent_runs). It bypasses RLS, so it records which agent acted in the audit log.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from fastapi import HTTPException, status
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.auth import CurrentUser
from app.config import settings

_pool: ConnectionPool | None = None


def open_pool() -> None:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            settings.database_url,
            min_size=1,
            max_size=10,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def _transaction() -> Iterator[psycopg.Connection]:
    open_pool()
    assert _pool is not None
    with _pool.connection() as conn, conn.transaction():
        yield conn


@contextmanager
def as_user(user: CurrentUser) -> Iterator[psycopg.Connection]:
    with _transaction() as conn:
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claims', %s, true)", [json.dumps(user.claims)])
        conn.execute("select set_config('app.actor', 'user', true)")
        # D-044: with an authenticator app enrolled, only an aal2 session reaches the data.
        # RLS enforces this anyway (migration 20261127000001); checking here gives the app a
        # clear answer instead of empty lists.
        if not conn.execute("select public.mfa_ok() as ok").fetchone()["ok"]:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "mfa_required",
                    "message": "Enter the code from your authenticator app to continue.",
                },
            )
        yield conn


@contextmanager
def as_service(actor: str) -> Iterator[psycopg.Connection]:
    """`actor` names the agent in the audit log, e.g. 'agent:planner'."""
    with _transaction() as conn:
        conn.execute("select set_config('app.actor', %s, true)", [actor])
        yield conn
