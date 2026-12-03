import os
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Which settings file to read: DAFTAR_ENV=local (default) -> .env, DAFTAR_ENV=uat -> .env.uat.
# Real environment variables always win over the file (that is how the VPS passes secrets).
DAFTAR_ENV = os.environ.get("DAFTAR_ENV", "local")
ENV_FILE = ".env" if DAFTAR_ENV == "local" else f".env.{DAFTAR_ENV}"


class Settings(BaseSettings):
    """Read from environment variables, then .env (or .env.<DAFTAR_ENV>)."""

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")

    env: Literal["development", "test", "uat", "staging", "judge"] = "development"

    # Postgres. The API connects as a privileged role and switches to `authenticated` with the
    # caller's JWT claims for every user request, so row-level security decides access.
    database_url: str = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"

    # Supabase Auth. With a JWT secret set, tokens are checked as HS256 (local and tests).
    # Without one, the project's public keys are fetched from its JWKS endpoint.
    supabase_url: str = "http://127.0.0.1:54321"

    @field_validator("supabase_url")
    @classmethod
    def _project_url(cls, v: str) -> str:
        """The project's base address. People often paste the REST URL (…/rest/v1/) from the
        dashboard; then the sign-in keys are looked up in the wrong place and every request is
        refused (UAT, 28 Nov). Strip it back to the base."""
        v = v.strip().rstrip("/")
        for suffix in ("/rest/v1", "/auth/v1"):
            if v.endswith(suffix):
                v = v[: -len(suffix)]
        return v

    supabase_jwt_secret: str = ""
    jwt_audience: str = "authenticated"

    supabase_service_role_key: str = ""

    # Judge account with sample documents (D-049). Password only in .env / .env.uat.
    judge_email: str = ""
    judge_password: str = ""

    # Renewal rules differ by emirate; users have no emirate field yet (D-035).
    default_emirate: str = "DXB"

    # Push reminders (D-051): the Firebase service-account key. Kept in secrets/, never in git.
    firebase_service_account_file: str = "secrets/firebase-service-account.json"

    # Web origins allowed to call the API from a browser, comma-separated
    # (e.g. "https://daftar.pages.dev"). In development any localhost port is allowed too.
    cors_origins: str = ""

    # Model gateway (D-031). Primary provider: your Ollama server in development, OpenRouter
    # for staging and judges (ADR 0003). Any OpenAI-compatible endpoint works.
    model_provider: Literal["groq", "ollama", "openrouter", "openai_compatible"] = "ollama"
    model_gateway_url: str = "http://127.0.0.1:11434"
    model_api_key: str = ""
    # Groq (https://console.groq.com): GROQ_API_KEY is used when MODEL_API_KEY is empty, and
    # GROQ_MODEL, when set, is the planner model.
    groq_api_key: str = ""
    groq_model: str = ""
    reader_model: str = "qwen2.5vl:7b"  # vision model that reads documents
    planner_model: str = "qwen3:8b"  # text model that words the plan
    # Optional second provider, used when the first fails twice (Daftar.md risk #1).
    fallback_provider: Literal["groq", "ollama", "openrouter", "openai_compatible", ""] = ""
    fallback_gateway_url: str = ""
    fallback_api_key: str = ""
    fallback_reader_model: str = ""
    fallback_planner_model: str = ""
    fallback_price_in_usd: float = 0.0  # USD per million tokens, like MODEL_PRICE_*_USD
    fallback_price_out_usd: float = 0.0
    model_timeout_seconds: float = 90.0
    # USD per million tokens, for agent_runs.cost_aed. 0 for your own Ollama server.
    model_price_in_usd: float = 0.0
    model_price_out_usd: float = 0.0

    # Langfuse tracing (D-037). Off while the keys are empty. Host defaults to Langfuse Cloud (EU).
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""

    confidence_threshold: float = 0.80  # below this, the Reader asks the user
    watch_window_days: int = 60  # Watcher wakes the Planner inside this window
    max_upload_bytes: int = 10 * 1024 * 1024  # matches the storage bucket limit


settings = Settings()
