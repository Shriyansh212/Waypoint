import re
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
    # "groq" / "gemini" use their free-tier OpenAI-compatible APIs (deployment on Render).
    llm_provider: Literal["claude_cli", "anthropic", "groq", "gemini"] = "claude_cli"
    groq_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    # Overrides the groq/gemini default model; empty keeps the built-in default.
    llm_model: str = ""
    claude_cli_path: str = "claude"
    # Rate-limit (429) and server (5xx) errors from Claude are retried with backoff.
    llm_max_retries: int = 4
    llm_retry_base_seconds: float = 2.0
    llm_retry_max_seconds: float = 30.0

    ors_base_url: str = "https://api.heigit.org/openrouteservice"
    # Wikimedia asks automated clients to identify themselves. Add contact details here
    # (via HTTP_USER_AGENT) if you deploy publicly; the default is deliberately generic.
    http_user_agent: str = "Waypoint/0.1 (itinerary planner)"

    # Weather-aware swaps: rain chance (percent, per hour) at which an outdoor stop is a problem,
    # and how often the in-process job re-checks trips that start soon (0 turns the job off).
    rain_threshold_pct: int = 60
    weather_job_interval_hours: float = 24
    # Staging only: "rain" replaces the live forecast with a canned wet one (see
    # app/tools/forecast_fixture.py). Empty (the default) uses Open-Meteo.
    forecast_fixture: str = ""

    # Group trips: the secret that signs invite and member links. Set GROUP_SECRET in deployment
    # (any long random string); without it a new one is made at every start, which only means
    # links issued before a restart stop working.
    group_secret: SecretStr = SecretStr("")
    group_invite_days: int = 30

    # Accounts (Phase 10.6). Sign-in is Google's: the OAuth client id (public, from Google Cloud
    # Console > Credentials > Web client). Empty means sign-in is off and the app runs anonymously.
    google_client_id: str = ""
    session_days: int = 30
    # The session cookie is httpOnly and Secure. SameSite "lax" is right when the page and the API
    # share a site (the Vercel rewrite of /api, or local dev); a page on vercel.app calling an API
    # on onrender.com is cross-site, needs "none", and is blocked by Safari and others anyway.
    session_cookie_secure: bool = True
    # "auto": None for a page on another site than the API (a Vercel page calling Render), Lax
    # otherwise. "none" and "lax" force one. SameSite=None needs Secure, so it only applies when
    # session_cookie_secure is on; browsers that block third-party cookies still need the
    # same-site setup (a Vercel rewrite of /api/*), see the README.
    session_cookie_samesite: Literal["auto", "lax", "none"] = "auto"

    # Claude spend guard: trip generations (and group plans) per UTC day. Signed-in users get more
    # than anonymous visitors (counted per browser cookie); `ip_limit_per_day` caps anonymous
    # visitors per address as well, so clearing cookies does not reset the allowance.
    generations_per_day: int = 5
    anon_generations_per_day: int = 2
    ip_limit_per_day: int = 10

    mongo_url: str = "mongodb://localhost:27017"
    mongo_db: str = "waypoint"

    # Browser origins allowed to call the API, comma-separated (CORS_ORIGINS), e.g. the Vercel
    # address "https://waypoint.vercel.app". Empty means no CORS headers at all, which is right
    # for local development because the Vite dev server proxies /api on the same origin.
    cors_origins: str = ""
    # Vercel gives every deployment its own URL (waypoint-<hash>-<account>.vercel.app), so one
    # exact origin goes stale. This optional full-match regex also allows those; keep it tight.
    cors_origin_regex: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        # Exact origins only: scheme + host, no path and no trailing slash, never "*".
        origins = []
        for raw in self.cors_origins.split(","):
            # A value pasted as a markdown link "[https://x](https://x)" means the URL inside.
            link = re.search(r"\((https?://[^)\s]+)\)", raw)
            origin = (link.group(1) if link else raw).strip().rstrip("/")
            if origin:
                origins.append(origin)
        return origins


@lru_cache
def get_settings() -> Settings:
    return Settings()
