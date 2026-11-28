"""Smoke test (D-057): one sample document end to end on a deployed API.

    DAFTAR_ENV=uat python -m app.smoke --api https://api.daftar.sugas-aitech.in

Signs in as the test account (TEST_USER_EMAIL / TEST_USER_PASSWORD in the settings file),
then: health -> consent -> read the sample visa photo on the server -> refresh the plan ->
the plan has steps for that visa -> the activity feed answers. The photo is the labelled
SAMPLE visa of the test family, so running it again saves nothing new (D-053: same document,
saved once). Exits 1 on the first failed step. Prints no secrets and no document fields.

Run it after every deploy (scripts/deploy.sh can call it); GitHub Actions is off, so this is
the staging check.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from app.config import settings
from app.test_data import _setting

PHOTO = Path(__file__).resolve().parent.parent / "eval" / "fixtures" / "img" / "a_visa.jpg"
EXPECTED = {"type": "residence_visa", "expiry_date": "2027-01-15"}


class SmokeFailed(Exception):
    pass


def sign_in(supabase_url: str, apikey: str, email: str, password: str) -> str:
    base = supabase_url.rstrip("/").removesuffix("/rest/v1")
    r = httpx.post(
        f"{base}/auth/v1/token?grant_type=password",
        headers={"apikey": apikey},
        json={"email": email, "password": password},
        timeout=30,
    )
    if r.status_code != 200:
        raise SmokeFailed(f"sign-in answered {r.status_code}")
    return r.json()["access_token"]


def run(api: httpx.Client, say: Callable[[str], None] = print) -> None:
    def step(name: str, check: Callable[[], str]) -> None:
        started = time.monotonic()
        try:
            detail = check()
        except SmokeFailed as err:
            say(f"FAIL  {name}: {err}")
            raise
        except (httpx.HTTPError, KeyError, ValueError, StopIteration) as err:
            say(f"FAIL  {name}: {type(err).__name__}")
            raise SmokeFailed(name) from err
        say(f"ok    {name} ({time.monotonic() - started:.1f}s){': ' + detail if detail else ''}")

    state: dict = {}

    def health() -> str:
        r = api.get("/health")
        if r.status_code != 200 or r.json().get("status") != "ok":
            raise SmokeFailed(f"/health answered {r.status_code}")
        return f"env {r.json().get('env')}"

    def consent() -> str:
        me = api.get("/me").json()
        if not me.get("consent_server_processing"):
            raise SmokeFailed("the test account has not agreed to server reading")
        people = api.get("/people").json()
        state["self"] = next(p["id"] for p in people if p.get("relation") == "self")
        return ""

    def read() -> str:
        r = api.post(
            "/documents/read",
            files={"file": (PHOTO.name, PHOTO.read_bytes(), "image/jpeg")},
            data={"person_id": state["self"]},
        )
        if r.status_code != 201:
            raise SmokeFailed(f"/documents/read answered {r.status_code}")
        doc = r.json()["document"]
        got = {k: doc.get(k) for k in EXPECTED}
        if got != EXPECTED:
            raise SmokeFailed(f"read {got}, expected {EXPECTED}")
        state["doc"] = doc["id"]
        return f"{doc['type']}, expires {doc['expiry_date']}"

    def plan() -> str:
        r = api.post("/plan/refresh")
        if r.status_code != 200:
            raise SmokeFailed(f"/plan/refresh answered {r.status_code}")
        body = r.json() or api.get("/plan").json()
        mine = [a for a in body["actions"] if a["payload"].get("document_id") == state["doc"]]
        if not mine:
            raise SmokeFailed("the plan has no step for the visa")
        return f"{len(body['actions'])} steps, {len(mine)} for the visa"

    def activity() -> str:
        r = api.get("/activity", params={"limit": 5})
        if r.status_code != 200:
            raise SmokeFailed(f"/activity answered {r.status_code}")
        return f"{len(r.json())} recent events"

    for name, check in [
        ("health", health),
        ("sign-in and consent", consent),
        ("read the sample visa photo", read),
        ("plan has steps for it", plan),
        ("activity feed", activity),
    ]:
        step(name, check)


def main() -> int:
    parser = argparse.ArgumentParser(description="Daftar smoke test: one document end to end.")
    parser.add_argument("--api", default="http://127.0.0.1:8000", help="API base URL")
    args = parser.parse_args()
    email, password = _setting("TEST_USER_EMAIL"), _setting("TEST_USER_PASSWORD")
    if not (email and password):
        print("Set TEST_USER_EMAIL and TEST_USER_PASSWORD in the settings file.")
        return 2
    # The password grant needs the project's public (anon / publishable) key, as the app uses.
    apikey = os.environ.get("SUPABASE_ANON_KEY") or _setting("SUPABASE_ANON_KEY")
    if not apikey:
        print("Set SUPABASE_ANON_KEY (the public key the app uses) in the settings file.")
        return 2
    try:
        token = sign_in(settings.supabase_url, apikey, email, password)
        with httpx.Client(
            base_url=args.api.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=180,
        ) as api:
            run(api)
    except SmokeFailed as err:
        print(f"Smoke test FAILED: {err}")
        return 1
    print("Smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
