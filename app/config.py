from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from environment variables (or services/api/.env in development)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: Literal["development", "staging", "judge"] = "development"
    supabase_url: str = "http://127.0.0.1:54321"
    supabase_service_role_key: str = ""
    model_gateway_url: str = "http://127.0.0.1:11434"  # Ollama in development
    confidence_threshold: float = 0.80  # below this, the Reader asks the user
    watch_window_days: int = 60  # Watcher wakes the Planner inside this window


settings = Settings()
