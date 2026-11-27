from fastapi.testclient import TestClient

from app.main import app


def test_health() -> None:
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_tokens_issued_a_few_seconds_ahead_are_accepted(monkeypatch) -> None:
    """Clock drift between Supabase and this server must not lock everyone out."""
    import time

    import jwt

    from app.auth import decode_token
    from app.config import settings

    monkeypatch.setattr(settings, "supabase_jwt_secret", "test-only-secret-with-at-least-32-chars!")
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": "u",
            "aud": "authenticated",
            "role": "authenticated",
            "iat": now + 5,
            "exp": now + 600,
        },
        settings.supabase_jwt_secret,
        algorithm="HS256",
    )
    assert decode_token(token)["sub"] == "u"


def test_supabase_url_from_the_rest_endpoint_is_fixed() -> None:
    from app.config import Settings

    base = "https://yczqqqyypyictlvdncgv.supabase.co"
    for pasted in (base, base + "/", base + "/rest/v1/", base + "/rest/v1", base + "/auth/v1"):
        assert Settings(supabase_url=pasted).supabase_url == base
