"""Phones registered for push reminders (D-087)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.auth import User
from app.db import as_user
from app.push import Message, PushNotConfigured, notify_user

router = APIRouter(tags=["devices"])


class DeviceIn(BaseModel):
    token: str = Field(min_length=20, max_length=4096)
    platform: Literal["android", "ios", "web"]


class Devices(BaseModel):
    count: int


@router.put("/devices", status_code=204)
def register_device(body: DeviceIn, user: User) -> Response:
    """Adds this phone, or refreshes it. A token that moved to another account (someone signed
    in as someone else on the same phone) now belongs to the caller only."""
    with as_user(user) as conn:
        # RLS hides other users' rows, so a token owned by someone else can't be updated here;
        # claim_device_token (security definer) removes the old owner's row first.
        conn.execute("select public.claim_device_token(%s)", [body.token])
        conn.execute(
            """insert into public.device_tokens (user_id, token, platform)
               values (%s, %s, %s)
               on conflict (token) do update
                 set platform = excluded.platform, last_seen_at = now()""",
            [user.id, body.token, body.platform],
        )
    return Response(status_code=204)


@router.delete("/devices/{token}", status_code=204)
def remove_device(token: str, user: User) -> Response:
    """Stops reminders to this phone (turning reminders off, or signing out)."""
    with as_user(user) as conn:
        conn.execute("delete from public.device_tokens where token = %s", [token])
    return Response(status_code=204)


@router.get("/devices", response_model=Devices)
def count_devices(user: User) -> dict:
    with as_user(user) as conn:
        row = conn.execute("select count(*) as count from public.device_tokens").fetchone()
    return {"count": row["count"]}


@router.post("/devices/test")
async def test_reminder(user: User) -> dict[str, int]:
    """Sends "Reminders are on" to the caller's phones, so they can see it works."""
    with as_user(user):  # checks sign-in level (D-044) before anything is sent
        pass
    try:
        return await run_in_threadpool(
            notify_user,
            user.id,
            Message(
                title="Reminders are on",
                body="Daftar will tell you here when a renewal is coming up.",
                data={"screen": "home"},
            ),
        )
    except PushNotConfigured as err:
        raise HTTPException(
            503,
            {"code": "push_not_configured", "message": "Reminders are not set up on the server."},
        ) from err
