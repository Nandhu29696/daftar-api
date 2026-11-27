"""D-057: the smoke test stops at the first failed step and says which."""

from __future__ import annotations

import httpx
import pytest

from app.smoke import SmokeFailed, run


def client(routes: dict[str, httpx.Response]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        return routes.get(f"{request.method} {request.url.path}", httpx.Response(404))

    return httpx.Client(base_url="http://api.test", transport=httpx.MockTransport(handler))


def test_every_step_passes() -> None:
    doc = {"id": "d1", "type": "residence_visa", "expiry_date": "2027-01-15"}
    api = client({
        "GET /health": httpx.Response(200, json={"status": "ok", "env": "uat"}),
        "GET /me": httpx.Response(200, json={"consent_server_processing": True}),
        "GET /people": httpx.Response(200, json=[{"id": "p1", "relation": "self"}]),
        "POST /documents/read": httpx.Response(201, json={"document": doc}),
        "POST /plan/refresh": httpx.Response(
            200, json={"actions": [{"payload": {"document_id": "d1"}}]}
        ),
        "GET /activity": httpx.Response(200, json=[]),
    })  # fmt: skip
    lines: list[str] = []
    run(api, lines.append)
    assert len(lines) == 5 and all(line.startswith("ok") for line in lines)


def test_a_failed_step_stops_the_run() -> None:
    api = client({
        "GET /health": httpx.Response(200, json={"status": "ok"}),
        "GET /me": httpx.Response(200, json={"consent_server_processing": False}),
    })  # fmt: skip
    lines: list[str] = []
    with pytest.raises(SmokeFailed):
        run(api, lines.append)
    assert lines[-1].startswith("FAIL  sign-in and consent")
