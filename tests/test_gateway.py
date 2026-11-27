"""D-031: retry once, then the fallback provider; JSON answers validated. No real model needed."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import BaseModel

from app.config import Settings
from app.gateway import GatewayError, ModelGateway, Provider, image_part, providers_from

PRIMARY = Provider("ollama", "http://ollama.test/v1", "", "qwen2.5vl:7b", "qwen3:8b")
FALLBACK = Provider(
    "openrouter (fallback)", "https://router.test/v1", "key", "qwen/qwen3-vl-30b", "qwen/qwen3-8b",
    price_in_usd=0.15, price_out_usd=0.60,
)  # fmt: skip


def ok(text: str, model: str = "m", tokens=(1000, 200)) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]},
        },
    )


def gateway(script, providers=(PRIMARY, FALLBACK)):
    """`script` gets each request and returns a response or raises."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return script(request, len(seen))

    gw = ModelGateway(list(providers), transport=httpx.MockTransport(handler), backoff_seconds=0)
    return gw, seen


def test_first_try_succeeds_with_the_task_model() -> None:
    gw, seen = gateway(lambda req, n: ok("hello", model="qwen3:8b"))
    result = gw.chat("planner", [{"role": "user", "content": "hi"}])
    assert result.text == "hello" and result.outcome == "ok"
    body = json.loads(seen[0].content)
    assert seen[0].url == "http://ollama.test/v1/chat/completions"
    assert body["model"] == "qwen3:8b" and body["temperature"] == 0
    assert "Authorization" not in seen[0].headers  # Ollama: no key


def test_reader_uses_the_vision_model_and_sends_the_image() -> None:
    gw, seen = gateway(lambda req, n: ok("{}"))
    message = {
        "role": "user",
        "content": [{"type": "text", "text": "read"}, image_part(b"\xff\xd8")],
    }
    gw.chat("reader", [message])
    body = json.loads(seen[0].content)
    assert body["model"] == "qwen2.5vl:7b"
    assert body["messages"][0]["content"][1]["image_url"]["url"].startswith(
        "data:image/jpeg;base64,"
    )


def test_a_503_is_retried_once() -> None:
    gw, seen = gateway(lambda req, n: httpx.Response(503) if n == 1 else ok("second time"))
    result = gw.chat("planner", [])
    assert result.text == "second time" and result.outcome == "retried"
    assert len(seen) == 2 and all("ollama.test" in str(r.url) for r in seen)


def test_two_timeouts_move_to_the_fallback_provider_with_cost() -> None:
    def script(req, n):
        if "ollama.test" in str(req.url):
            raise httpx.ReadTimeout("slow", request=req)
        return ok("from fallback", tokens=(10_000, 2_000))

    gw, seen = gateway(script)
    result = gw.chat("reader", [])
    assert result.provider == "openrouter (fallback)"
    assert [a.get("error") for a in result.attempts] == ["timeout", "timeout", None]
    assert seen[-1].headers["Authorization"] == "Bearer key"
    # 10k in × $0.15/M + 2k out × $0.60/M = $0.0027 → AED 0.009916
    assert result.cost_aed == pytest.approx(0.0027 * 3.6725, abs=1e-6)


def test_a_bad_key_is_not_retried_on_the_same_provider() -> None:
    gw, seen = gateway(lambda req, n: httpx.Response(401) if n == 1 else ok("fallback"))
    result = gw.chat("planner", [])
    assert result.text == "fallback"
    assert len(seen) == 2 and "router.test" in str(seen[1].url)


def test_everything_failing_raises_with_the_attempts_but_no_prompt() -> None:
    gw, _ = gateway(lambda req, n: httpx.Response(500))
    with pytest.raises(GatewayError) as info:
        gw.chat("planner", [{"role": "user", "content": "784-1991-0000101-1"}])
    assert len(info.value.attempts) == 4
    assert "784-" not in json.dumps(info.value.attempts)  # no document data in errors


def test_no_fallback_configured_fails_after_one_retry() -> None:
    gw, seen = gateway(lambda req, n: httpx.Response(502), providers=(PRIMARY,))
    with pytest.raises(GatewayError):
        gw.chat("planner", [])
    assert len(seen) == 2


class Dates(BaseModel):
    expiry_date: str
    confidence: float


def test_json_answer_is_validated_even_inside_fences() -> None:
    gw, seen = gateway(
        lambda req, n: ok('```json\n{"expiry_date": "2027-01-20", "confidence": 0.95}\n```')
    )
    parsed, result = gw.chat_json("reader", [], Dates)
    assert parsed.expiry_date == "2027-01-20"
    assert json.loads(seen[0].content)["response_format"] == {"type": "json_object"}


def test_invalid_json_gets_one_repair_request() -> None:
    answers = ["Sorry, I think it is 20 Jan.", '{"expiry_date": "2027-01-20", "confidence": 0.9}']
    gw, seen = gateway(lambda req, n: ok(answers[n - 1]))
    parsed, result = gw.chat_json("reader", [{"role": "user", "content": "read"}], Dates)
    assert parsed.confidence == 0.9
    assert "not valid JSON" in json.loads(seen[1].content)["messages"][-1]["content"]


def test_settings_build_ollama_and_openrouter_urls() -> None:
    cfg = Settings(
        model_provider="ollama",
        model_gateway_url="http://192.168.1.20:11434/",
        fallback_provider="openrouter",
        fallback_api_key="k",
        fallback_price_in_usd=0.06,
        fallback_price_out_usd=1.96,
    )
    primary, fallback = providers_from(cfg)
    assert (fallback.price_in_usd, fallback.price_out_usd) == (0.06, 1.96)  # cost is logged
    assert primary.base_url == "http://192.168.1.20:11434/v1"
    assert fallback.base_url == "https://openrouter.ai/api/v1"
    assert fallback.reader_model == cfg.reader_model  # falls back to the same model names


def test_groq_uses_its_url_key_and_planner_model() -> None:
    cfg = Settings(
        model_provider="groq",
        model_gateway_url="",
        groq_api_key="gsk_test",
        groq_model="openai/gpt-oss-120b",
        reader_model="qwen/qwen3.8-27b",
        fallback_provider="",  # whatever .env says
    )
    (groq,) = providers_from(cfg)
    assert groq.base_url == "https://api.groq.com/openai/v1"
    assert groq.api_key == "gsk_test"
    assert groq.planner_model == "openai/gpt-oss-120b"
    assert groq.reader_model == "qwen/qwen3.8-27b"


def test_gpt_oss_gets_low_reasoning_effort() -> None:
    gpt = Provider(
        "groq", "https://api.groq.com/openai/v1", "k", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"
    )
    gw, seen = gateway(lambda req, n: ok("ready"), providers=(gpt,))
    gw.chat("planner", [])
    gw.chat("reader", [])
    assert json.loads(seen[0].content)["reasoning_effort"] == "low"
    assert "reasoning_effort" not in json.loads(seen[1].content)


def test_rate_limit_waits_as_told_but_not_too_long(monkeypatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr("app.gateway.time.sleep", waits.append)
    limited = {"retry-after": "7"}
    gw, _ = gateway(lambda req, n: httpx.Response(429, headers=limited) if n == 1 else ok("hi"))
    assert gw.chat("reader", []).text == "hi"
    assert waits == [7.0]


def test_a_long_rate_limit_goes_straight_to_the_fallback(monkeypatch) -> None:
    """A daily token limit says 'try again in 10 minutes': don't wait, use the other provider."""
    waits: list[float] = []
    monkeypatch.setattr("app.gateway.time.sleep", waits.append)
    daily = {"retry-after": "629"}
    gw, seen = gateway(
        lambda req, n: (
            httpx.Response(429, headers=daily)
            if "ollama.test" in str(req.url)
            else ok("from fallback")
        )
    )
    result = gw.chat("reader", [])
    assert result.provider == "openrouter (fallback)" and waits == []
    assert len(seen) == 2  # one refusal, then the fallback; no retry on the limited provider
