"""Model gateway (D-031): one way to call any model, with retry and a second provider.

Every provider is reached through the OpenAI-compatible chat API, which Ollama
(`<server>/v1`), OpenRouter and most open-model hosts all offer. So moving from your Ollama
server to OpenRouter is a change in .env, not in code.

On a timeout, a connection error, a 429 or a 5xx, the call is retried once; if it fails again,
the fallback provider (when set) is tried the same way. Errors that retrying cannot fix
(a bad key, an unknown model) skip straight to the fallback. When everything fails, the caller
gets a GatewayError and keeps the last confirmed plan (Agent Card: "retries once, then tells
the user").
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ValidationError

from app.config import Settings, settings
from app.tracing import Tracer, tracer

Task = Literal["reader", "planner"]

AED_PER_USD = 3.6725  # pegged
RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
MAX_WAIT_SECONDS = 20.0  # longest wait before the one retry (a 429's retry-after)


class GatewayError(RuntimeError):
    """Every provider failed. `attempts` lists what was tried, without prompt contents."""

    def __init__(self, message: str, attempts: list[dict[str, Any]]):
        super().__init__(message)
        self.attempts = attempts


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str  # OpenAI-compatible base, ending in /v1
    api_key: str
    reader_model: str
    planner_model: str
    price_in_usd: float = 0.0  # per million tokens
    price_out_usd: float = 0.0

    def model_for(self, task: Task) -> str:
        return self.reader_model if task == "reader" else self.planner_model


@dataclass
class GatewayResult:
    text: str
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    attempts: list[dict[str, Any]] = field(default_factory=list)
    cost_aed: float = 0.0
    trace_id: str | None = None  # Langfuse trace (D-037), when tracing is on

    @property
    def outcome(self) -> str:
        """For agent_runs.outcome: 'retried' if anything failed before this answer."""
        return "retried" if len(self.attempts) > 1 else "ok"


def _openai_base(provider: str, url: str) -> str:
    url = url.rstrip("/")
    if provider == "ollama" and not url.endswith("/v1"):
        return url + "/v1"  # Ollama serves the OpenAI-compatible API under /v1
    if provider == "openrouter" and not url:
        return "https://openrouter.ai/api/v1"
    if provider == "groq" and (not url or "11434" in url):
        return "https://api.groq.com/openai/v1"
    return url


def providers_from(cfg: Settings) -> list[Provider]:
    groq = cfg.model_provider == "groq"
    found = [
        Provider(
            name=cfg.model_provider,
            base_url=_openai_base(cfg.model_provider, cfg.model_gateway_url),
            api_key=cfg.model_api_key or (cfg.groq_api_key if groq else ""),
            reader_model=cfg.reader_model,
            planner_model=(cfg.groq_model or cfg.planner_model) if groq else cfg.planner_model,
            price_in_usd=cfg.model_price_in_usd,
            price_out_usd=cfg.model_price_out_usd,
        )
    ]
    if cfg.fallback_provider:
        found.append(
            Provider(
                name=f"{cfg.fallback_provider} (fallback)",
                base_url=_openai_base(cfg.fallback_provider, cfg.fallback_gateway_url),
                api_key=cfg.fallback_api_key
                or (cfg.groq_api_key if cfg.fallback_provider == "groq" else ""),
                reader_model=cfg.fallback_reader_model or cfg.reader_model,
                planner_model=cfg.fallback_planner_model or cfg.planner_model,
                price_in_usd=cfg.fallback_price_in_usd,
                price_out_usd=cfg.fallback_price_out_usd,
            )
        )
    return found


def image_part(data: bytes, mime: str = "image/jpeg") -> dict[str, Any]:
    """A document photo as a chat message part. Sent only with server-processing consent."""
    encoded = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}


def parse_json[M: BaseModel](text: str, model_cls: type[M]) -> M:
    """Models sometimes wrap JSON in ``` fences or add a sentence; take the object only."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the model's answer")
    return model_cls.model_validate(json.loads(text[start : end + 1]))


class ModelGateway:
    def __init__(
        self,
        providers: list[Provider] | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float | None = None,
        backoff_seconds: float = 1.0,
        trace: Tracer | None = None,
    ):
        self.providers = providers or providers_from(settings)
        self._tracer = trace or tracer
        self._client = httpx.Client(
            transport=transport, timeout=timeout or settings.model_timeout_seconds
        )
        self._backoff = backoff_seconds

    def close(self) -> None:
        self._client.close()

    def chat(
        self,
        task: Task,
        messages: list[dict[str, Any]],
        *,
        json_output: bool = False,
        temperature: float = 0.0,
        max_tokens: int = 2048,
    ) -> GatewayResult:
        attempts: list[dict[str, Any]] = []
        began = datetime.now(UTC)
        for provider in self.providers:
            for attempt in (1, 2):
                started = time.monotonic()
                try:
                    result = self._call(
                        provider, task, messages, json_output, temperature, max_tokens
                    )
                except _Failure as failure:
                    attempts.append(
                        {
                            "provider": provider.name,
                            "model": provider.model_for(task),
                            "attempt": attempt,
                            "error": failure.reason,
                            "latency_ms": int((time.monotonic() - started) * 1000),
                        }
                    )
                    if not failure.retryable or failure.retry_after > MAX_WAIT_SECONDS:
                        # Retrying cannot fix it, or the provider asks for a long wait (a daily
                        # token limit says minutes): go to the next provider now.
                        break
                    if attempt == 1:
                        # Rate limits say how long to wait; never wait long on a user's request.
                        time.sleep(min(max(self._backoff, failure.retry_after), MAX_WAIT_SECONDS))
                    continue
                result.latency_ms = int((time.monotonic() - started) * 1000)
                attempts.append(
                    {"provider": provider.name, "model": result.model, "attempt": attempt}
                )
                result.attempts = attempts
                result.trace_id = self._tracer.record(
                    task,
                    messages,
                    model=result.model,
                    provider=result.provider,
                    started=began,
                    ended=datetime.now(UTC),
                    output=result.text,
                    tokens_in=result.tokens_in,
                    tokens_out=result.tokens_out,
                    cost_aed=result.cost_aed,
                    attempts=attempts,
                )
                return result
        last = attempts[-1] if attempts else {}
        self._tracer.record(
            task,
            messages,
            model=str(last.get("model", "")),
            provider=str(last.get("provider", "")),
            started=began,
            ended=datetime.now(UTC),
            output=None,
            attempts=attempts,
            error="no provider answered",
        )
        raise GatewayError("No model provider answered. Try again in a few minutes.", attempts)

    def chat_json[M: BaseModel](
        self, task: Task, messages: list[dict[str, Any]], model_cls: type[M]
    ) -> tuple[M, GatewayResult]:
        """Ask for JSON and validate it. One more try if the answer is not valid."""
        result = self.chat(task, messages, json_output=True)
        try:
            return parse_json(result.text, model_cls), result
        except (ValueError, ValidationError) as err:
            repair = [
                *messages,
                {"role": "assistant", "content": result.text},
                {
                    "role": "user",
                    "content": "That was not valid JSON for the required shape "
                    f"({type(err).__name__}). Reply again with only the JSON object.",
                },
            ]
            second = self.chat(task, repair, json_output=True)
            second.attempts = result.attempts + second.attempts
            return parse_json(second.text, model_cls), second

    def _call(
        self,
        provider: Provider,
        task: Task,
        messages: list[dict[str, Any]],
        json_output: bool,
        temperature: float,
        max_tokens: int,
    ) -> GatewayResult:
        body: dict[str, Any] = {
            "model": provider.model_for(task),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_output:
            body["response_format"] = {"type": "json_object"}
        if body["model"].startswith("openai/gpt-oss"):
            # Reasoning model: keep thinking short so the tokens go to the answer.
            body["reasoning_effort"] = "low"
        headers = {"Content-Type": "application/json"}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        try:
            response = self._client.post(
                f"{provider.base_url}/chat/completions", json=body, headers=headers
            )
        except httpx.TimeoutException as err:
            raise _Failure("timeout", retryable=True) from err
        except httpx.TransportError as err:
            raise _Failure(f"connection: {type(err).__name__}", retryable=True) from err

        if response.status_code != 200:
            raise _Failure(
                f"http {response.status_code}",
                retryable=response.status_code in RETRYABLE_STATUS,
                retry_after=_seconds(response.headers.get("retry-after")),
            )
        try:
            data = response.json()
            text = data["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as err:
            raise _Failure("malformed response", retryable=True) from err

        usage = data.get("usage") or {}
        tokens_in = int(usage.get("prompt_tokens") or 0)
        tokens_out = int(usage.get("completion_tokens") or 0)
        cost_usd = (tokens_in * provider.price_in_usd + tokens_out * provider.price_out_usd) / 1e6
        return GatewayResult(
            text=text,
            provider=provider.name,
            model=data.get("model") or body["model"],
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=0,
            cost_aed=round(cost_usd * AED_PER_USD, 6),
        )


def _seconds(header: str | None) -> float:
    try:
        return max(float(header or 0), 0.0)
    except ValueError:
        return 0.0  # an HTTP date instead of seconds: use the normal backoff


class _Failure(Exception):
    def __init__(self, reason: str, retryable: bool, retry_after: float = 0.0):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable
        self.retry_after = retry_after


_shared: ModelGateway | None = None


def get_gateway() -> ModelGateway:
    """FastAPI dependency: one gateway (and HTTP connection pool) per process."""
    global _shared
    if _shared is None:
        _shared = ModelGateway()
    return _shared
