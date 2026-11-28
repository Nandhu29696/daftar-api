"""Langfuse tracing (D-037): one trace per model call, with names and numbers taken out.

Off until LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set. Events go to Langfuse's public
ingestion API (`POST /api/public/ingestion`) from a background thread, so a slow or broken
Langfuse never slows or breaks a user's request. No SDK is needed.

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
from datetime import UTC, datetime
from typing import Any

import httpx

from app.config import settings

log = logging.getLogger("daftar.tracing")

# JSON keys whose values identify a person or a document. Matched case-insensitively.
SENSITIVE_KEYS = {
    "name",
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
        self._url = (host or "https://cloud.langfuse.com").rstrip("/") + "/api/public/ingestion"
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
        trace_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        meta = {"provider": provider, "cost_aed": cost_aed, "attempts": attempts or []}
        batch = [
            {
                "id": str(uuid.uuid4()),
                "timestamp": now,
                "type": "trace-create",
                "body": {
                    "id": trace_id,
                    "name": task,
                    "timestamp": started.isoformat(),
                    "tags": ["daftar", settings.env],
                    "metadata": meta,
                },
            },
            {
                "id": str(uuid.uuid4()),
                "timestamp": now,
                "type": "generation-create",
                "body": {
                    "id": str(uuid.uuid4()),
                    "traceId": trace_id,
                    "name": task,
                    "model": model,
                    "startTime": started.isoformat(),
                    "endTime": ended.isoformat(),
                    "input": redact(messages),
                    "output": redact(output) if output is not None else None,
                    "usage": {"input": tokens_in, "output": tokens_out, "unit": "TOKENS"},
                    "metadata": meta,
                    "level": "ERROR" if error else "DEFAULT",
                    "statusMessage": error,
                },
            },
        ]
        if self._background:
            threading.Thread(target=self._send, args=(batch,), daemon=True).start()
        else:
            self._send(batch)
        return trace_id

    def _send(self, batch: list[dict[str, Any]]) -> None:
        try:
            with httpx.Client(transport=self._transport, timeout=10) as client:
                r = client.post(self._url, json={"batch": batch}, auth=self._auth)
            if r.status_code >= 300:
                log.warning("langfuse ingestion answered %s", r.status_code)
        except httpx.HTTPError as err:
            log.warning("langfuse unreachable: %s", type(err).__name__)


tracer = Tracer(settings.langfuse_public_key, settings.langfuse_secret_key, settings.langfuse_host)
