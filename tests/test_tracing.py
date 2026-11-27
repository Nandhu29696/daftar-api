"""D-037: Langfuse traces leave out photos, names and document numbers, and never block."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx

from app.gateway import ModelGateway, image_part
from app.tracing import Tracer, redact
from tests.test_gateway import PRIMARY, ok

NOW = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)


def tracer(sent: list[dict]) -> Tracer:
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append({"auth": request.headers.get("authorization"), **json.loads(request.content)})
        return httpx.Response(207, json={"successes": [], "errors": []})

    return Tracer("pk-test", "sk-test", "https://lf.test", httpx.MockTransport(handler), False)


def test_off_without_keys() -> None:
    assert Tracer().enabled is False
    assert Tracer().record("reader", [], model="m", provider="p", started=NOW, ended=NOW,
                           output="x") is None  # fmt: skip


def test_names_numbers_and_photos_are_taken_out() -> None:
    answer = json.dumps({
        "doc_type": "emirates_id",
        "fields": {"name_en": {"value": "Aisha Rahman"},
                   "id_number": {"value": "784-1990-1234567-1"},
                   "expiry_date": {"value": "2027-01-20", "confidence": 0.95}},
    })  # fmt: skip
    messages = [
        {"role": "system", "content": "Read the card."},
        {"role": "user", "content": [{"type": "text", "text": "read"}, image_part(b"\xff\xd8")]},
        {"role": "user", "content": "My ID is 784 1990 1234567 1, passport N1234567. When?"},
    ]
    out = json.dumps(redact({"in": messages, "out": answer}))
    for secret in ("Aisha", "784", "1234567", "base64", "N1234567"):
        assert secret not in out, secret
    assert "2027-01-20" in out  # dates stay: they are what a trace is for
    assert "[image]" in out and "[redacted]" in out


def test_one_trace_per_call_with_tokens_and_cost() -> None:
    sent: list[dict] = []
    gw = ModelGateway(
        [PRIMARY],
        transport=httpx.MockTransport(
            lambda r: ok('{"a": 1}', model="qwen3:8b", tokens=(900, 100))
        ),
        trace=tracer(sent),
    )
    result = gw.chat("planner", [{"role": "user", "content": "hi"}])
    assert result.trace_id
    (call,) = sent
    assert call["auth"].startswith("Basic ")
    trace, gen = call["batch"]
    assert trace["type"] == "trace-create" and trace["body"]["id"] == result.trace_id
    assert gen["type"] == "generation-create" and gen["body"]["traceId"] == result.trace_id
    assert gen["body"]["usage"] == {"input": 900, "output": 100, "unit": "TOKENS"}
    assert gen["body"]["model"] == "qwen3:8b"


def test_a_failed_call_is_traced_as_an_error() -> None:
    sent: list[dict] = []
    gw = ModelGateway(
        [PRIMARY],
        transport=httpx.MockTransport(lambda r: httpx.Response(401)),
        trace=tracer(sent),
        backoff_seconds=0,
    )
    try:
        gw.chat("planner", [{"role": "user", "content": "hi"}])
    except Exception:  # noqa: BLE001, S110
        pass
    assert sent[0]["batch"][1]["body"]["level"] == "ERROR"


def test_langfuse_down_never_breaks_the_call() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    broken = Tracer("pk", "sk", "https://lf.test", httpx.MockTransport(down), False)
    gw = ModelGateway([PRIMARY], transport=httpx.MockTransport(lambda r: ok("hi")), trace=broken)
    assert gw.chat("planner", [{"role": "user", "content": "hi"}]).text == "hi"
