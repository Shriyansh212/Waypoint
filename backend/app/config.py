from functools import lru_cache
from pathlib import Path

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

    mongo_url: str = "mongodb://localhost:27017"
    mongo_db: str = "waypoint"


@lru_cache
def get_settings() -> Settings:
    return Settings()
