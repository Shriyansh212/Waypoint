"""What the chat endpoint needs from the outside world, in one swappable bundle."""

import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date

from app.chat.tools import ForecastFn, SectionsFn
from app.config import Settings
from app.models.wiki import WikiSection
from app.planner.llm import LLMClient, LLMUsage, create_llm_client
from app.tools import forecast
from app.tools.wikivoyage import wikivoyage_sections

logger = logging.getLogger("waypoint.chat")

GUIDE_TTL_SECONDS = 3600
RATE_LIMIT_REQUESTS = 20
RATE_LIMIT_WINDOW_SECONDS = 600


@dataclass
class ChatServices:
    llm_factory: Callable[[], LLMClient]
    sections: SectionsFn
    forecast: ForecastFn
    today: Callable[[], date] = date.today
    hits: dict[str, deque[float]] = field(default_factory=dict)

    def allow(self, trip_id: str, now: float | None = None) -> bool:
        """At most RATE_LIMIT_REQUESTS chat turns per trip per window: each turn costs money."""
        now = time.monotonic() if now is None else now
        window = self.hits.setdefault(trip_id, deque())
        while window and now - window[0] > RATE_LIMIT_WINDOW_SECONDS:
            window.popleft()
        if len(window) >= RATE_LIMIT_REQUESTS:
            return False
        window.append(now)
        return True


def default_services(settings: Settings) -> ChatServices:
    cache: dict[str, tuple[float, list[WikiSection]]] = {}

    async def sections(city: str) -> list[WikiSection]:
        hit = cache.get(city.lower())
        if hit and time.monotonic() - hit[0] < GUIDE_TTL_SECONDS:
            return hit[1]
        found = await wikivoyage_sections(city, settings=settings)
        cache[city.lower()] = (time.monotonic(), found)
        return found

    async def fc(lat: float, lon: float, start: date, end: date):
        return await forecast(lat, lon, start, end, settings=settings)

    async def on_usage(usage: LLMUsage) -> None:
        logger.info(
            "chat_usage model=%s in=%d out=%d cost_usd=%s (%s)",
            usage.model,
            usage.input_tokens,
            usage.output_tokens,
            usage.cost_usd,
            usage.cost_source,
        )

    return ChatServices(
        llm_factory=lambda: create_llm_client(settings, on_usage=on_usage),
        sections=sections,
        forecast=fc,
    )


__all__ = ["Awaitable", "ChatServices", "default_services"]
