"""Ask Daftar (D-054): answers about the user's own documents and plan, nothing more.

1. scope.check() declines out-of-scope requests in code, before any model is called.
2. The model answers from the user's documents and plan only (prompts/assistant.md), and may
   decline too; its category maps to the same messages and official channels.
3. The answer is checked: one that claims Daftar did something (paid, submitted, booked) is
   replaced, because Daftar only acts after approval on the Plan screen.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agents import scope
from app.gateway import GatewayResult, ModelGateway

PROMPT = (Path(__file__).parent / "prompts" / "assistant.md").read_text(encoding="utf-8")
MAX_QUESTION_CHARS = 500
MAX_ANSWER_CHARS = 800

# "I have paid", "I've submitted", "I booked": Daftar never acts from a chat.
_CLAIMS_ACTION = re.compile(
    r"\bI(?: have|'ve)?\s+(?:already\s+)?(?:paid|submitted|filed|booked|sent|renewed|applied|"
    r"emailed|transferred|cancelled|canceled)\b",
    re.IGNORECASE,
)
NO_ACTIONS = (
    "I can't do that from here. Open your Plan to see the steps you can approve: calendar "
    "entries, reminders, checklists and message drafts."
)


class ModelAnswer(BaseModel):
    in_scope: bool
    category: str | None = None
    answer: str | None = Field(default=None, max_length=4000)


@dataclass
class Reply:
    kind: Literal["answer", "decline"]
    text: str
    category: scope.Category | None = None
    channel: scope.Channel | None = None
    run: GatewayResult | None = None


def decline(d: scope.Decline, run: GatewayResult | None = None) -> Reply:
    return Reply("decline", d.message, d.category, d.channel, run)


def answer(gateway: ModelGateway, question: str, context: dict[str, Any], today: date) -> Reply:
    """Answer one in-scope question (scope.check() has already passed it). Raises
    GatewayError, or ValueError when the model gives no valid answer."""
    payload = {"today": today.isoformat(), "question": question, **context}
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    out, run = gateway.chat_json("planner", messages, ModelAnswer)
    if not out.in_scope:
        category = out.category if out.category in scope.MESSAGES else "unrelated"
        return decline(
            scope.Decline(category, scope.MESSAGES[category], _channel(category, question)), run
        )
    text = (out.answer or "").strip()
    if not text:
        raise ValueError("empty answer")
    if _CLAIMS_ACTION.search(text):
        text = NO_ACTIONS
    if len(text) > MAX_ANSWER_CHARS:
        text = text[:MAX_ANSWER_CHARS].rsplit(" ", 1)[0] + "…"
    return Reply("answer", text, run=run)


def _channel(category: str, question: str) -> scope.Channel | None:
    if category in ("other_person", "unrelated"):
        return None
    return scope.channel_for(category, question)
