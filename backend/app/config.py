from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Not used until later phases; empty defaults let the app boot without them.
    anthropic_api_key: SecretStr = SecretStr("")
    geoapify_key: SecretStr = SecretStr("")
    ors_key: SecretStr = SecretStr("")
    voyage_api_key: SecretStr = SecretStr("")

    # "claude_cli" shells out to the authenticated `claude` CLI (local dev, no API key);
    # "anthropic" calls the Messages API with ANTHROPIC_API_KEY (deployment).
    llm_provider: Literal["claude_cli", "anthropic"] = "claude_cli"
    claude_cli_path: str = "claude"
    # Rate-limit (429) and server (5xx) errors from Claude are retried with backoff.
    llm_max_retries: int = 4
    llm_retry_base_seconds: float = 2.0
    llm_retry_max_seconds: float = 30.0

    ors_base_url: str = "https://api.heigit.org/openrouteservice"
    # Wikimedia asks automated clients to identify themselves. Add contact details here
    # (via HTTP_USER_AGENT) if you deploy publicly; the default is deliberately generic.
    http_user_agent: str = "Waypoint/0.1 (itinerary planner)"

    mongo_url: str = "mongodb://localhost:27017"
    mongo_db: str = "waypoint"


@lru_cache
def get_settings() -> Settings:
    return Settings()
