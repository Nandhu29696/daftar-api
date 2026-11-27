"""Push reminders through Firebase Cloud Messaging, HTTP v1 API (D-051).

The API signs in to Google as the Firebase service account (secrets/firebase-service-account.json,
never committed) and sends one message per registered phone. Tokens that Firebase reports as
gone are deleted, so a reinstalled or signed-out phone stops getting messages.

The Watcher (D-050) calls `notify_user` for renewal reminders; `POST /devices/test` calls it so
a user can check reminders reach their phone.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

import httpx
import jwt

from app.config import settings
from app.db import as_service

log = logging.getLogger(__name__)

_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


class SendResult(StrEnum):
    SENT = "sent"
    GONE = "gone"  # the app was uninstalled or the token replaced: delete it
    FAILED = "failed"  # try again later


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    # Small string values the app uses to open the right screen, e.g. {"screen": "plan"}.
    # Never document numbers or names: notifications show on the lock screen.
    data: dict[str, str] | None = None


class PushNotConfigured(RuntimeError):
    pass


class FcmClient:
    def __init__(self, service_account: dict, http: httpx.Client | None = None):
        self._sa = service_account
        self._http = http or httpx.Client(timeout=10)
        self._token: str | None = None
        self._token_expires = 0.0

    @property
    def project_id(self) -> str:
        return self._sa["project_id"]

    def _access_token(self) -> str:
        """OAuth token for the service account, cached until a minute before it expires."""
        now = time.time()
        if self._token and now < self._token_expires - 60:
            return self._token
        assertion = jwt.encode(
            {
                "iss": self._sa["client_email"],
                "scope": _SCOPE,
                "aud": self._sa["token_uri"],
                "iat": int(now),
                "exp": int(now) + 3600,
            },
            self._sa["private_key"],
            algorithm="RS256",
        )
        r = self._http.post(
            self._sa["token_uri"],
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        r.raise_for_status()
        body = r.json()
        self._token = body["access_token"]
        self._token_expires = now + int(body.get("expires_in", 3600))
        return self._token

    def send(self, token: str, message: Message) -> SendResult:
        payload = {
            "message": {
                "token": token,
                "notification": {"title": message.title, "body": message.body},
                "data": message.data or {},
                "android": {"priority": "high", "notification": {"channel_id": "reminders"}},
            }
        }
        try:
            r = self._http.post(
                f"https://fcm.googleapis.com/v1/projects/{self.project_id}/messages:send",
                headers={"Authorization": f"Bearer {self._access_token()}"},
                json=payload,
            )
        except httpx.HTTPError as err:
            log.warning("FCM unreachable: %s", type(err).__name__)
            return SendResult.FAILED
        if r.status_code == 200:
            return SendResult.SENT
        # 404 UNREGISTERED: app removed; 400 INVALID_ARGUMENT on the token: not a real token.
        status = (r.json().get("error", {}).get("status") if r.content else "") or ""
        if r.status_code == 404 or status == "UNREGISTERED":
            return SendResult.GONE
        if r.status_code == 400 and status == "INVALID_ARGUMENT":
            return SendResult.GONE
        log.warning("FCM refused a message: %s %s", r.status_code, status)
        return SendResult.FAILED


@lru_cache(maxsize=1)
def get_fcm() -> FcmClient:
    path = Path(settings.firebase_service_account_file)
    if not path.is_file() or path.stat().st_size == 0:  # deploy.sh leaves an empty file
        raise PushNotConfigured(f"No Firebase service account at {path}")
    return FcmClient(json.loads(path.read_text(encoding="utf-8")))


def notify_user(user_id: str, message: Message, fcm: FcmClient | None = None) -> dict[str, int]:
    """Sends to every phone the user registered; removes tokens Firebase says are gone."""
    fcm = fcm or get_fcm()
    with as_service("system:push") as conn:
        tokens = [
            r["token"]
            for r in conn.execute(
                "select token from public.device_tokens where user_id = %s", [user_id]
            ).fetchall()
        ]
    counts = {result.value: 0 for result in SendResult}
    gone: list[str] = []
    for token in tokens:
        result = fcm.send(token, message)
        counts[result.value] += 1
        if result is SendResult.GONE:
            gone.append(token)
    if gone:
        with as_service("system:push") as conn:
            conn.execute("delete from public.device_tokens where token = any(%s)", [gone])
    return counts
