"""Weather-aware swaps: the state kept on a trip and what the API returns about it."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.models.edit import EditOp

Venue = Literal["indoor", "outdoor", "mixed"]
# "categories": read from the place's own categories. "inferred": guessed by the model for
# places whose categories say nothing; shown to the traveller as a guess.
TagSource = Literal["categories", "inferred"]


class VenueTag(BaseModel):
    tag: Venue
    source: TagSource


class WetStop(BaseModel):
    """An outdoor stop with a rain chance at or over the threshold while the traveller is there."""

    place_id: str
    name: str
    date: str
    day: int  # trip day number
    start: str  # "HH:MM"
    rain_pct: int


class SwapProposal(BaseModel):
    rev: int  # the plan this was worked out for; a later edit makes it stale
    signature: str  # same swap + same forecast = same signature (see "dismissed")
    operations: list[EditOp]  # applied through PATCH /items like any edit
    lines: list[str]  # one plain sentence per operation
    wet: list[WetStop]  # the problem it solves
    still_wet: int  # outdoor stops still at risk after the swap (0 when it fully solves it)
    checks_passed: int
    checks_total: int


class WeatherState(BaseModel):
    checked_at: datetime
    status: Literal[
        "clear",  # no outdoor stop is at risk
        "proposal",  # there is a swap to accept or reject
        "no_fix",  # outdoor stops are at risk and no swap fits
        "dismissed",  # the traveller said no to exactly this proposal
        "not_in_range",  # the trip is not within the 16-day forecast
        "unavailable",  # the forecast could not be fetched
        "stale",  # the plan was edited after the proposal was made; check again
    ]
    message: str
    threshold: int
    wet: list[WetStop] = Field(default_factory=list)
    proposal: SwapProposal | None = None
    tags: dict[str, VenueTag] = Field(default_factory=dict)
    dismissed: str | None = None  # signature of a rejected proposal
