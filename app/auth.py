"""Who is calling: verify the Supabase access token on every request (D-030)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings

_bearer = HTTPBearer(auto_error=False)
log = logging.getLogger("daftar.auth")

# Clocks drift: a token Supabase issued a moment "in the future" by this server's clock must
# still work, so the issued-at time isn't checked. Expiry is checked exactly (no leeway).


@dataclass(frozen=True)
class CurrentUser:
    id: str
    claims: dict[str, Any]


@lru_cache(maxsize=1)
def _jwks_client() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{settings.supabase_url}/auth/v1/.well-known/jwks.json")


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "unauthorized", "message": detail},
        headers={"WWW-Authenticate": "Bearer"},
    )


def decode_token(token: str) -> dict[str, Any]:
    options = {"require": ["exp", "sub", "aud"], "verify_iat": False}
    try:
        if settings.supabase_jwt_secret:
            return jwt.decode(
                token,
                settings.supabase_jwt_secret,
                algorithms=["HS256"],
                audience=settings.jwt_audience,
                options=options,
            )
        key = _jwks_client().get_signing_key_from_jwt(token).key
        return jwt.decode(
            token,
            key,
            algorithms=["ES256", "RS256"],
            audience=settings.jwt_audience,
            options=options,
        )
    except jwt.ExpiredSignatureError as err:
        raise _unauthorized("Your session has expired. Sign in again.") from err
    except jwt.PyJWTError as err:
        # Say why in the server log (never the token), so a misconfigured server is easy to
        # tell from a bad token: e.g. PyJWKClientConnectionError = can't reach SUPABASE_URL.
        log.warning(
            "token rejected: %s: %s (supabase_url=%s, hs256=%s)",
            type(err).__name__,
            err,
            settings.supabase_url,
            bool(settings.supabase_jwt_secret),
        )
        raise _unauthorized("Sign in to continue.") from err


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("Sign in to continue.")
    claims = decode_token(credentials.credentials)
    if claims.get("role") != "authenticated":
        raise _unauthorized("Sign in to continue.")
    return CurrentUser(id=claims["sub"], claims=claims)


User = Annotated[CurrentUser, Depends(current_user)]
