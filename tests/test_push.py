"""FCM sender (D-051): token signing, message shape, and what each Firebase answer means."""

from __future__ import annotations

import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.push import FcmClient, Message, SendResult

TOKEN = "phone-token-" + "x" * 40


@pytest.fixture(scope="module")
def service_account() -> dict:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return {
        "project_id": "daftar-test",
        "client_email": "push@daftar-test.iam.gserviceaccount.com",
        "token_uri": "https://oauth2.example.test/token",
        "private_key": pem,
        "_public": key.public_key(),
    }


def fake_google(fcm_status: int = 200, fcm_error: str | None = None):
    seen: dict[str, list] = {"token": [], "send": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.example.test":
            seen["token"].append(request)
            return httpx.Response(200, json={"access_token": "ya29.test", "expires_in": 3600})
        seen["send"].append(request)
        if fcm_status == 200:
            return httpx.Response(200, json={"name": "projects/daftar-test/messages/1"})
        return httpx.Response(fcm_status, json={"error": {"status": fcm_error}})

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_message_goes_to_the_v1_api_with_a_signed_token(service_account) -> None:
    http, seen = fake_google()
    fcm = FcmClient(service_account, http)
    result = fcm.send(
        TOKEN, Message("Renew soon", "Your visa renewal opens on 16 Dec.", {"screen": "plan"})
    )

    assert result is SendResult.SENT
    grant = dict(httpx.QueryParams(seen["token"][0].content.decode()))
    claims = jwt.decode(
        grant["assertion"],
        service_account["_public"],
        algorithms=["RS256"],
        audience=service_account["token_uri"],
    )
    assert claims["iss"] == service_account["client_email"]
    assert claims["scope"].endswith("/auth/firebase.messaging")

    send = seen["send"][0]
    assert send.url.path == "/v1/projects/daftar-test/messages:send"
    assert send.headers["Authorization"] == "Bearer ya29.test"
    body = json.loads(send.content)["message"]
    assert body["token"] == TOKEN
    assert body["notification"] == {
        "title": "Renew soon",
        "body": "Your visa renewal opens on 16 Dec.",
    }
    assert body["data"] == {"screen": "plan"}


def test_access_token_is_reused(service_account) -> None:
    http, seen = fake_google()
    fcm = FcmClient(service_account, http)
    fcm.send(TOKEN, Message("a", "b"))
    fcm.send(TOKEN, Message("a", "b"))
    assert len(seen["token"]) == 1
    assert len(seen["send"]) == 2


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        (404, "NOT_FOUND", SendResult.GONE),
        (400, "UNREGISTERED", SendResult.GONE),
        (400, "INVALID_ARGUMENT", SendResult.GONE),
        (429, "RESOURCE_EXHAUSTED", SendResult.FAILED),
        (503, "UNAVAILABLE", SendResult.FAILED),
    ],
)
def test_what_firebase_answers_mean(service_account, status, error, expected) -> None:
    http, _ = fake_google(status, error)
    assert FcmClient(service_account, http).send(TOKEN, Message("a", "b")) is expected
