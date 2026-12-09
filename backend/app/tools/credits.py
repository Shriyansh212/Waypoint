"""Geoapify credit accounting, so cost per trip can be reported.

The credit amounts below are ESTIMATES from Geoapify's public pricing as we understand it,
not figures reported by the API. Check them against your plan's pricing page and adjust
the constants; every call is logged with its inputs so past events can be re-priced.
"""

import logging
import math
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.tools._http import now

logger = logging.getLogger("waypoint.credits")

GEOCODE_CREDITS = 1  # per geocoding request
DETAILS_CREDITS = 1  # per place-details request
PLACES_BLOCK = 20  # places are billed per block of this many results
PLACES_CREDITS_PER_BLOCK = 1


def places_credits(result_count: int) -> int:
    """A places request costs at least one block, then one more per extra PLACES_BLOCK results."""
    return max(1, math.ceil(result_count / PLACES_BLOCK)) * PLACES_CREDITS_PER_BLOCK


class CreditEvent(BaseModel):
    at: datetime = Field(default_factory=now)
    trip_id: str | None = None
    endpoint: str  # e.g. "geoapify.places"
    credits: int
    detail: dict[str, Any] = Field(default_factory=dict)


class CreditLedger(BaseModel):
    """Collects the credits spent by one unit of work (normally one trip)."""

    trip_id: str | None = None
    events: list[CreditEvent] = Field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(event.credits for event in self.events)

    def by_endpoint(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for event in self.events:
            totals[event.endpoint] = totals.get(event.endpoint, 0) + event.credits
        return totals

    def record(self, endpoint: str, credits: int, **detail: Any) -> CreditEvent:
        event = CreditEvent(trip_id=self.trip_id, endpoint=endpoint, credits=credits, detail=detail)
        self.events.append(event)
        logger.info(
            "credits=%s endpoint=%s trip=%s detail=%s", credits, endpoint, self.trip_id, detail
        )
        return event
