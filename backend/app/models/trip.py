"""What the trip API stores and returns."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.graph.state import (
    AttemptRecord,
    Brief,
    Leg,
    ShortlistEntry,
    Stay,
    TripCopy,
    UserRequest,
)
from app.models.climate import ClimateSummary
from app.models.geo import Photo
from app.models.place import HoursConfidence, OpeningHours
from app.models.quota import Quota
from app.models.weather import WeatherState
from app.planner.llm import LLMUsage
from app.planning.models import DayPlan, Dropped, TransferItem, Violation

TripStatus = Literal["running", "complete", "needs_user_input", "failed"]
TERMINAL_STATUSES: frozenset[str] = frozenset({"complete", "needs_user_input", "failed"})


class TripEvent(BaseModel):
    seq: int  # 1-based, strictly increasing per trip; also the SSE event id
    node: str  # a graph node, or "trip" for the final event
    phase: Literal["start", "done", "warning", "error"]
    message: str
    at: str  # ISO-8601 UTC


class NodeUsage(BaseModel):
    node: str
    calls: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cost_usd: float | None


class UsageSummary(BaseModel):
    calls: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cost_usd: float | None
    cost_basis: str  # how to read cost_usd
    by_node: list[NodeUsage]
    by_model: dict[str, float | None] = Field(default_factory=dict)  # model -> cost_usd


class PlaceSummary(BaseModel):
    id: str
    name: str
    lat: float
    lon: float
    address: str | None = None
    categories: list[str] = Field(default_factory=list)
    website: str | None = None
    hours_confidence: HoursConfidence
    # The weekly opening windows when they could be read, else the raw OSM text (which may use
    # syntax we do not model) so the page can still show what is known.
    opening_hours: OpeningHours | None = None
    opening_hours_raw: str | None = None
    photo: Photo | None = None  # licensed Wikimedia Commons image, always with its credit


class ChecksSummary(BaseModel):
    total: int
    passed: int
    failed: int
    warnings: int
    items: list[Violation]  # every failure and warning, in plain English


class Source(BaseModel):
    name: str
    url: str
    license: str | None = None


class TripResult(BaseModel):
    city: str | None
    days: list[DayPlan]
    places: list[PlaceSummary]
    shortlist: list[ShortlistEntry]
    dropped: list[Dropped]
    unmatched_must_dos: list[str]
    stay: Stay | None
    texts: TripCopy | None
    brief: Brief | None
    climate: ClimateSummary | None
    checks: ChecksSummary
    attempts: list[AttemptRecord]  # each pick -> validate pass, for debugging the retry loop
    estimated_cost_usd: float  # sum of per-place ESTIMATES for what is scheduled, not prices
    geoapify_credits: int
    sources: list[Source]
    # Multi-city trips only. `legs` holds one complete single-city result per city, in travel
    # order; the top-level fields above are then the merged view (all days, all places).
    # `transfers[i]` is the travel day from city i to city i+1.
    transfers: list[TransferItem] = Field(default_factory=list)
    legs: list["TripResult"] = Field(default_factory=list)


class TripResponse(BaseModel):
    id: str
    status: TripStatus
    created_at: datetime
    updated_at: datetime
    request: UserRequest
    result: TripResult | None = None
    usage: UsageSummary | None = None
    usage_calls: list[LLMUsage] = Field(default_factory=list)
    error: str | None = None
    event_count: int = 0
    share_id: str | None = None  # set while a read-only link exists
    # Editing (Phase 10.2). `editable` is False for trips planned before it existed.
    editable: bool = False
    version_count: int = 0  # how many edits can be undone
    pins: dict[str, str] = Field(default_factory=dict)  # place id -> "HH:MM" pinned start
    weather: WeatherState | None = None  # the latest rain check, with any swap proposal
    # `can_edit` is whether the caller may change this trip (the browser that planned it, or a
    # member of its group); the page hides its edit controls otherwise.
    can_edit: bool = False
    can_share: bool = False  # the owner only: members of a group trip may edit but not share
    group_id: str | None = None


class CreateTripResponse(BaseModel):
    id: str
    quota: Quota | None = None  # what is left of today's generations


class ShareResponse(BaseModel):
    share_id: str


class SharedRequest(BaseModel):
    """What a visitor of a shared link may see of the request. No free text, no trip id."""

    destination: str | None
    start_date: date
    end_date: date
    interests: list[str]
    pace: str | None
    budget: float | None
    must_do: list[str]
    travellers: int
    legs: list[Leg] = Field(default_factory=list)


class SharedTripResponse(BaseModel):
    """The read-only view behind a share link: the plan, never usage, cost or debug data."""

    status: TripStatus
    request: SharedRequest
    result: TripResult


TripResult.model_rebuild()
