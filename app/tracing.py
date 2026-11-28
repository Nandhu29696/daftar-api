"""Langfuse tracing (D-037): one trace per model call, with names and numbers taken out.

Off until LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set. Each call is one OpenTelemetry
span (OTLP/HTTP JSON) sent to Langfuse's `POST /api/public/otel/v1/traces` from a background
thread, so a slow or broken Langfuse never slows or breaks a user's request. No SDK is needed.
(The legacy /api/public/ingestion API was removed from Langfuse Cloud on 16 Nov 2026.)

What is sent: the task (reader, planner, assistant), the model and provider, tokens, time,
cost in AED, the retries, and the prompt and answer after `redact`. What never is: photos
(replaced by "[image]"), and the values of fields that name a person or a document (names,
ID, passport, policy and contract numbers, sponsor, landlord, address). Any long run of digits
left in free text (an Emirates ID typed into a question) is masked too. No user id is sent:
agent_runs.trace_id links a trace back to its run inside our own database.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from datetime import datetime
from typing import Any

import httpx

from app.config import settings

log = logging.getLogger("daftar.tracing")

# JSON keys whose values identify a person or a document. Matched case-insensitively.
SENSITIVE_KEYS = {
    "name",
    "person",
    "tenant_name",
    "landlord_name",
    "name_en",
    "name_ar",
    "member_name",
    "id_number",
    "passport_number",
    "file_number",
    "policy_number",
    "contract_number",
    "sponsor",
    "landlord",
    "property",
    "email",
    "phone",
}
_EID = re.compile(r"784[-\s]?\d{4}[-\s]?\d{7}[-\s]?\d")
_LONG_NUMBER = re.compile(r"(?<![\d-])(?:[A-Z]{0,2}\d[\d\s-]{4,}\d)(?![\d-])")
_DATE_LIKE = re.compile(r"^\d{4}-\d{2}-\d{2}$|^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}$")


def _mask_text(text: str) -> str:
    text = _EID.sub("[id-number]", text)

    def number(m: re.Match[str]) -> str:
        found = m.group(0).strip()
        # Dates are what the trace is for (was the expiry read right?); keep them.
        return m.group(0) if _DATE_LIKE.match(found) else "[number]"

    return _LONG_NUMBER.sub(number, text)


_NAME_KEYS = {"name", "person", "name_en", "member_name", "tenant_name", "landlord_name", "sponsor"}
_SAMPLE_MARK = re.compile(r"\((sample)\)|-\s*sample\b", re.IGNORECASE)


def names_in(value: Any, found: set[str] | None = None) -> set[str]:
    """Every word of every name held under a name key, anywhere in `value` (JSON inside
    strings too). Used to mask those names where they reappear in free text, such as a
    model's answer ("Aisha's Emirates ID expires...")."""
    found = set() if found is None else found
    if isinstance(value, dict):
        for k, v in value.items():
            if k.lower() in _NAME_KEYS and isinstance(v, str):
                for part in re.findall(r"[^\W\d_]{3,}", _SAMPLE_MARK.sub(" ", v)):
                    if part.lower() != "sample":
                        found.add(part)
            else:
                names_in(v, found)
    elif isinstance(value, list):
        for v in value:
            names_in(v, found)
    elif isinstance(value, str):
        start, end = value.find("{"), value.rfind("}")
        if 0 <= start < end:
            try:
                names_in(json.loads(value[start : end + 1]), found)
            except ValueError:
                pass
    return found


def mask_names(value: Any, names: set[str]) -> Any:
    """`value` with each of `names` replaced by [name] in every string."""
    if not names:
        return value
    pattern = re.compile(
        r"\b(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")\b"
    )
    if isinstance(value, dict):
        return {k: mask_names(v, names) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_names(v, names) for v in value]
    if isinstance(value, str):
        return pattern.sub("[name]", value)
    return value


def redact(value: Any) -> Any:
    """A copy safe to leave our servers: sensitive keys blanked, images dropped, numbers masked.
    JSON inside a string (a prompt carrying context, a model's answer) is redacted as JSON."""
    if isinstance(value, dict):
        if value.get("type") == "image_url":
            return {"type": "image_url", "image_url": "[image]"}
        return {
            k: ("[redacted]" if k.lower() in SENSITIVE_KEYS and v not in (None, "") else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        start, end = value.find("{"), value.rfind("}")
        if 0 <= start < end:
            try:
                inner = json.loads(value[start : end + 1])
            except ValueError:
                pass
            else:
                body = json.dumps(redact(inner), ensure_ascii=False)
                return _mask_text(value[:start]) + body + _mask_text(value[end + 1 :])
        return _mask_text(value)
    return value


class Tracer:
    def __init__(
        self,
        public_key: str = "",
        secret_key: str = "",
        host: str = "",
        transport: httpx.BaseTransport | None = None,
        background: bool = True,
    ):
        self.enabled = bool(public_key and secret_key)
        self._auth = (public_key, secret_key)
        self._url = (host or "https://cloud.langfuse.com").rstrip(
            "/"
        ) + "/api/public/otel/v1/traces"
        self._transport = transport
        self._background = background

    def record(
        self,
        task: str,
        messages: list[dict[str, Any]],
        *,
        model: str,
        provider: str,
        started: datetime,
        ended: datetime,
        output: str | None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_aed: float = 0.0,
        attempts: list[dict[str, Any]] | None = None,
        error: str | None = None,
    ) -> str | None:
        """Send one trace. Returns its id (for agent_runs.trace_id), or None when off."""
        if not self.enabled:
            return None
        trace_id = uuid.uuid4().hex  # OTLP: 32 hex characters
        # Names seen anywhere in the call are masked everywhere, the answer included.
        names = names_in(messages) | names_in(output)
        meta = {"provider": provider, "cost_aed": cost_aed, "attempts": attempts or []}
        attrs = {
            "langfuse.trace.name": task,
            "langfuse.trace.tags": json.dumps(["daftar", settings.env]),
            "langfuse.observation.type": "generation",
            "langfuse.observation.level": "ERROR" if error else "DEFAULT",
            "langfuse.observation.input": json.dumps(
                mask_names(redact(messages), names), ensure_ascii=False
            ),
            "langfuse.observation.metadata": json.dumps(meta, ensure_ascii=False),
            "gen_ai.request.model": model,
            "gen_ai.usage.input_tokens": tokens_in,
            "gen_ai.usage.output_tokens": tokens_out,
        }
        if output is not None:
            attrs["langfuse.observation.output"] = json.dumps(
                mask_names(redact(output), names), ensure_ascii=False
            )
        if error:
            attrs["langfuse.observation.status_message"] = error
        span = {
            "traceId": trace_id,
            "spanId": uuid.uuid4().hex[:16],
            "name": task,
            "kind": 1,
            "startTimeUnixNano": str(int(started.timestamp() * 1e9)),
            "endTimeUnixNano": str(int(ended.timestamp() * 1e9)),
            "attributes": [_attr(k, v) for k, v in attrs.items()],
            "status": {"code": 2, "message": error} if error else {"code": 1},
        }
        body = {
            "resourceSpans": [
                {
                    "resource": {"attributes": [_attr("service.name", "daftar-api")]},
                    "scopeSpans": [{"scope": {"name": "daftar.gateway"}, "spans": [span]}],
                }
            ]
        }
        if self._background:
            threading.Thread(target=self._send, args=(body,), daemon=True).start()
        else:
            self._send(body)
        return trace_id

    def _send(self, body: dict[str, Any]) -> None:
        try:
            with httpx.Client(transport=self._transport, timeout=10) as client:
                r = client.post(
                    self._url,
                    json=body,
                    auth=self._auth,
                    headers={"x-langfuse-ingestion-version": "4"},
                )
            if r.status_code >= 300:
                log.warning("langfuse OTLP answered %s", r.status_code)
        except httpx.HTTPError as err:
            log.warning("langfuse unreachable: %s", type(err).__name__)


def _attr(key: str, value: Any) -> dict[str, Any]:
    """One OTLP attribute."""
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": str(value)}}


tracer = Tracer(settings.langfuse_public_key, settings.langfuse_secret_key, settings.langfuse_host)
