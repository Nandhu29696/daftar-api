"""Check the model setup in .env:  uv run python -m app.gateway_check

1. Lists the models the server has, and says whether READER_MODEL and PLANNER_MODEL are there.
2. Sends one tiny prompt to each model and shows the answer time.
Sends no documents or personal data.
"""

from __future__ import annotations

import sys

import httpx

from app.config import settings
from app.gateway import GatewayError, ModelGateway, providers_from


def _models_on(base_url: str, api_key: str) -> list[str] | None:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        response = httpx.get(f"{base_url}/models", headers=headers, timeout=15)
        response.raise_for_status()
        return sorted(m.get("id", "") for m in response.json().get("data", []))
    except (httpx.HTTPError, ValueError) as err:
        print(f"   could not list models: {type(err).__name__}: {err}")
        return None


def main() -> int:
    ok = True
    for provider in providers_from(settings):
        print(f"\n{provider.name}: {provider.base_url}")
        models = _models_on(provider.base_url, provider.api_key)
        if models is not None:
            print(f"   {len(models)} models available")
            for task in ("reader", "planner"):
                name = provider.model_for(task)
                found = name in models
                ok &= found
                hint = "" if found else "   <- not found: pull it (ollama pull …) or fix the name"
                print(f"   {task:8} {name}: {'found' if found else 'MISSING'}{hint}")

        gateway = ModelGateway([provider], backoff_seconds=0)
        for task in ("planner", "reader"):
            try:
                result = gateway.chat(
                    task,
                    [{"role": "user", "content": "Reply with the single word: ready"}],
                    max_tokens=300,
                )
                print(
                    f"   {task:8} answered in {result.latency_ms} ms: {result.text.strip()[:40]!r}"
                )
            except GatewayError as err:
                ok = False
                reasons = ", ".join(a.get("error", "?") for a in err.attempts)
                print(f"   {task:8} FAILED ({reasons})")
        gateway.close()

    print("\nAll good." if ok else "\nSomething needs fixing (see above).")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
