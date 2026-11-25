"""Shared fixtures for API tests that need the local Supabase database.

Start it with `supabase db start` (or `npx supabase db start`). Without a reachable database
these tests are skipped, so the pure unit tests still run anywhere.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator

import jwt
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import settings

TEST_JWT_SECRET = "test-only-secret-with-at-least-32-characters!!"  # noqa: S105


def _db_available() -> bool:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=2):
            return True
    except psycopg.OperationalError:
        return False


@pytest.fixture(scope="session")
def db_url() -> str:
    if not _db_available():
        pytest.skip("local Supabase database not running (supabase db start)")
    return settings.database_url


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
