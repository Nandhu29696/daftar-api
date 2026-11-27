"""Shared fixtures for API tests that need a database with Daftar's migrations.

These tests create sign-up accounts directly in `auth.users` and delete them afterwards, so
they run only when you name the database on purpose:

    $env:TEST_DATABASE_URL = "postgresql://..."   # a test or UAT database, never production
    pytest -q

Without TEST_DATABASE_URL they are skipped and the unit tests still run anywhere. The normal
DATABASE_URL in .env is never used by tests.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable, Iterator

import jwt
import psycopg
import pytest
from fastapi.testclient import TestClient

# Tests never call a second model provider, whatever the developer's .env says. Set before
# app.config is imported; environment variables win over .env.
os.environ["FALLBACK_PROVIDER"] = ""
# ...and never send traces to Langfuse (D-037).
os.environ["LANGFUSE_PUBLIC_KEY"] = ""
os.environ["LANGFUSE_SECRET_KEY"] = ""

from app.config import settings  # noqa: E402

TEST_JWT_SECRET = "test-only-secret-with-at-least-32-characters!!"  # noqa: S105
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture(scope="session")
def db_url() -> str:
    if not TEST_DATABASE_URL:
        pytest.skip("set TEST_DATABASE_URL to run the database tests")
    try:
        with psycopg.connect(TEST_DATABASE_URL, connect_timeout=10):
            pass
    except psycopg.OperationalError as err:
        pytest.skip(f"TEST_DATABASE_URL not reachable: {err}")
    settings.database_url = TEST_DATABASE_URL  # the app's pool uses it from here on
    return TEST_DATABASE_URL


@pytest.fixture(scope="session")
def client(db_url: str) -> Iterator[TestClient]:
    settings.supabase_jwt_secret = TEST_JWT_SECRET
    from app.main import app

    with TestClient(app) as c:
        yield c


def make_token(user_id: str, **overrides) -> str:
    claims = {
        "sub": user_id,
        "aud": "authenticated",
        "role": "authenticated",
        "exp": int(time.time()) + 600,
        **overrides,
    }
    return jwt.encode(claims, overrides.pop("_secret", TEST_JWT_SECRET), algorithm="HS256")


class TestUser:
    def __init__(self, user_id: str, client: TestClient):
        self.id = user_id
        self.headers = {"Authorization": f"Bearer {make_token(user_id)}"}
        self._client = client

    def get(self, path, **kw):
        return self._client.get(path, headers=self.headers, **kw)

    def post(self, path, **kw):
        return self._client.post(path, headers=self.headers, **kw)

    def put(self, path, **kw):
        return self._client.put(path, headers=self.headers, **kw)

    def patch(self, path, **kw):
        return self._client.patch(path, headers=self.headers, **kw)

    def delete(self, path, **kw):
        return self._client.delete(path, headers=self.headers, **kw)


@pytest.fixture
def new_user(client: TestClient, db_url: str) -> Iterator[Callable[[], TestUser]]:
    """Creates sign-up accounts (the auth trigger makes their profile) and removes them after."""
    created: list[str] = []

    def make() -> TestUser:
        user_id = str(uuid.uuid4())
        with psycopg.connect(db_url, autocommit=True) as conn:
            conn.execute(
                "insert into auth.users (id, email, raw_user_meta_data) values (%s, %s, %s)",
                [user_id, f"{user_id}@example.test", '{"name": "Test User"}'],
            )
        created.append(user_id)
        return TestUser(user_id, client)

    yield make
    with psycopg.connect(db_url, autocommit=True) as conn:
        for user_id in created:
            conn.execute("delete from auth.users where id = %s", [user_id])
            conn.execute("delete from public.users where id = %s", [user_id])
