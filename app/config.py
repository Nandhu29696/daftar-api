from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from environment variables (or services/api/.env in development)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: Literal["development", "test", "staging", "judge"] = "development"

    # Postgres. The API connects as a privileged role and switches to `authenticated` with the
    # caller's JWT claims for every user request, so row-level security decides access.
    database_url: str = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"

    # Supabase Auth. With a JWT secret set, tokens are checked as HS256 (local and tests).
    # Without one, the project's public keys are fetched from its JWKS endpoint.
    supabase_url: str = "http://127.0.0.1:54321"
    supabase_jwt_secret: str = ""
    jwt_audience: str = "authenticated"

    supabase_service_role_key: str = ""
    model_gateway_url: str = "http://127.0.0.1:11434"  # Ollama in development
    confidence_threshold: float = 0.80  # below this, the Reader asks the user
    watch_window_days: int = 60  # Watcher wakes the Planner inside this window
    max_upload_bytes: int = 10 * 1024 * 1024  # matches the storage bucket limit


settings = Settings()
