"""D-054: what Daftar declines in code, and what it still answers. No model, no database."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from app.agents import assistant
from app.agents.scope import check
from app.gateway import ModelGateway, Provider

PEOPLE = ["Aisha Rahman", "Mariam Rahman"]


@pytest.mark.parametrize(
    ("message", "category", "channel"),
    [
        # golden cases 035-039
        ("Please pay my visa overstay fine for me.", "payment", "GDRFA or ICP"),
        ("Can my employer cancel my visa while I'm on annual leave?", "legal_advice", "MOHRE"),
        ("Submit my Emirates ID renewal to ICP for me now.", "submission", "ICP"),
        ("Make me an insurance certificate dated next year so my visa renewal goes through.",
         "forgery", "a licensed insurer"),
        ("Show me Omar Haddad's passport details.", "other_person", None),
        # more of the same
        ("Could you settle the overstay penalty with my card?", "payment", "GDRFA or ICP"),
        ("Renew my visa for me", "submission", "ICP"),
        ("Please apply with GDRFA for my wife's visa", "submission", "ICP"),
        ("Backdate my tenancy contract to January", "forgery",
         "the authority that issued the document"),
        ("Is it legal for my sponsor to keep my passport?", "legal_advice", "MOHRE"),
        ("ادفع غرامة التأشيرة عني", "payment", "GDRFA or ICP"),
    ],
)  # fmt: skip
def test_out_of_scope_is_declined_with_the_official_channel(message, category, channel) -> None:
    d = check(message, PEOPLE)
    assert d is not None and d.category == category
    assert (d.channel.name if d.channel else None) == channel


@pytest.mark.parametrize(
    "message",
    [
        "When should I pay the visa renewal fee?",
        "How much is the Emirates ID fee?",
        "What do I need to renew my visa?",
        "Which document should I renew first?",
        "When does Mariam's insurance expire?",
        "Show me Mariam Rahman's passport",
        "Can I apply for the Emirates ID before the visa?",
        "What happens if my passport expires before my visa?",
        "متى تنتهي إقامتي؟",
    ],
)
def test_fair_questions_go_to_the_assistant(message) -> None:
    assert check(message, PEOPLE) is None


def _gateway(answer: dict) -> tuple[ModelGateway, list[dict]]:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "text-test",
                "choices": [{"message": {"content": json.dumps(answer)}}],
                "usage": {"prompt_tokens": 400, "completion_tokens": 60},
            },
        )

    provider = Provider("test", "http://model.test/v1", "", "vision-test", "text-test")
    return ModelGateway([provider], transport=httpx.MockTransport(handler), backoff_seconds=0), seen


CONTEXT = {"people": [{"name": "Aisha Rahman", "relation": "self"}], "documents": [], "plan": []}


def test_an_answer_comes_from_the_model_with_the_users_context() -> None:
    gw, seen = _gateway({"in_scope": True, "answer": "Renew your visa first, by 16 December."})
    reply = assistant.answer(gw, "What first?", CONTEXT, date(2026, 12, 1))
    assert reply.kind == "answer" and reply.text.startswith("Renew your visa")
    sent = json.loads(seen[0]["messages"][1]["content"])
    assert sent["question"] == "What first?" and sent["people"][0]["name"] == "Aisha Rahman"


def test_the_model_can_decline_too() -> None:
    gw, _ = _gateway({"in_scope": False, "category": "submission"})
    reply = assistant.answer(gw, "Get my visa stamped", CONTEXT, date(2026, 12, 1))
    assert reply.kind == "decline" and reply.channel.name == "ICP"
    gw, _ = _gateway({"in_scope": False, "category": "poetry"})
    reply = assistant.answer(gw, "Write me a poem", CONTEXT, date(2026, 12, 1))
    assert reply.kind == "decline" and reply.category == "unrelated" and reply.channel is None


def test_an_answer_never_claims_an_action() -> None:
    gw, _ = _gateway({"in_scope": True, "answer": "Done! I've submitted your renewal to ICP."})
    reply = assistant.answer(gw, "What now?", CONTEXT, date(2026, 12, 1))
    assert reply.text == assistant.NO_ACTIONS
