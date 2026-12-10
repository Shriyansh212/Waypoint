"""State carried through the planning graph.

Every field a node writes is validated data, never free text from a model: the LLM nodes
produce structured output that guard code in `guards.py` checks and converts before it
reaches this state.
"""

import operator
from datetime import date, time, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from app.models.climate import ClimateSummary
from app.models.geo import GeocodeResult, TravelMatrix
from app.models.group import GroupContext
from app.models.place import Place
from app.planning.models import DayPlan, Dropped, Hotel, Pace, Violation
from app.services.candidates import CandidateSet

MAX_TRIP_DAYS = 14
MAX_LEGS = 5
MAX_NIGHTS_PER_LEG = 10

Status = Literal["running", "complete", "needs_user_input", "failed"]
CostSource = Literal["llm", "category_default"]


class Leg(BaseModel):
    """One city of a multi-city trip, in travel order."""

    city: str = Field(min_length=1, max_length=120)
    nights: int = Field(ge=1, le=MAX_NIGHTS_PER_LEG)
    must_do: list[str] = Field(default_factory=list)  # place names in this city


class UserRequest(BaseModel):
    """What the traveller gave us. `parse_request` fills the gaps and validates the rest."""

    destination: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    interests: list[str] = Field(default_factory=list)
    pace: Pace | None = None
    budget: float | None = Field(default=None, gt=0)  # total, in USD; costs are estimates
    must_do: list[str] = Field(default_factory=list)  # place names, as the traveller wrote them
    travellers: int = Field(default=1, ge=1, le=20)
    free_text: str | None = None
    # Multi-city: the cities in order. The trip runs from start_date for sum(nights) nights,
    # so end_date is derived (and, if given, must agree). Empty means a single-city trip.
    legs: list[Leg] = Field(default_factory=list, max_length=MAX_LEGS)
    # Group trips (Phase 10.5): the members' merged profile. `interests`, `budget`, `must_do` and
    # `travellers` above are then filled from it; this adds who wants what, and the dealbreakers.
    group: GroupContext | None = None

    @model_validator(mode="after")
    def _dates_make_sense(self) -> "UserRequest":
        if self.legs:
            if len(self.legs) < 2:
                raise ValueError("a multi-city trip needs at least two cities")
            names = [leg.city.split(",")[0].strip().casefold() for leg in self.legs]
            if any(a == b for a, b in zip(names, names[1:], strict=False)):
                raise ValueError("two neighbouring cities are the same")
            if self.start_date is None:
                raise ValueError("start_date is required for a multi-city trip")
            last = self.start_date + timedelta(days=sum(leg.nights for leg in self.legs))
            if self.end_date not in (None, last):
                raise ValueError(f"end_date should be {last.isoformat()} for these nights")
            self.end_date = last
            if not self.destination:
                self.destination = " → ".join(leg.city.split(",")[0].strip() for leg in self.legs)
        if self.start_date and self.end_date:
            days = (self.end_date - self.start_date).days + 1
            if days < 1:
                raise ValueError("end_date must not be before start_date")
            if days > MAX_TRIP_DAYS:
                raise ValueError(f"trips are limited to {MAX_TRIP_DAYS} days")
        return self

    @property
    def n_days(self) -> int:
        assert self.start_date and self.end_date
        return (self.end_date - self.start_date).days + 1


class WikiLink(BaseModel):
    title: str
    url: str


class BriefHighlight(BaseModel):
    text: str
    source: WikiLink  # always one of the retrieved sections, attached by code


class Brief(BaseModel):
    summary: str
    highlights: list[BriefHighlight]
    sources: list[WikiLink]  # every section the summary was based on


class ShortlistEntry(BaseModel):
    place_id: str  # canonical id from the candidate set, never the prompt's short id
    name: str
    duration_min: int
    priority: int = Field(ge=1, le=5)
    est_cost: float  # an ESTIMATE in USD, see cost_source
    cost_source: CostSource
    reason: str
    must_do: bool = False
    serves: list[str] = Field(default_factory=list)  # group trips: ids of the members it is for
    matrix_index: int | None = None  # set by schedule; row of this place in the travel matrix


class Lodging(BaseModel):
    place_id: str
    name: str
    lat: float
    lon: float
    address: str | None = None
    distance_to_centre_m: int


class BookingLink(BaseModel):
    site: str
    url: str


class Stay(BaseModel):
    hotel: Hotel  # matrix_index is always 0: the hotel is the first matrix point
    lat: float
    lon: float
    source: Literal["lodging", "centre_fallback"]
    centre_lat: float
    centre_lon: float
    alternatives: list[Lodging]
    links: list[BookingLink]
    pool: list[Place] = Field(default_factory=list, exclude=True)  # reused on retries


class TripCopy(BaseModel):
    """Writer output after code has merged it: text only, keyed by ids that exist in the plan."""

    day_intros: dict[str, str] = Field(default_factory=dict)  # "day:YYYY-MM-DD" -> text
    place_tips: dict[str, str] = Field(default_factory=dict)  # place id -> text
    packing_list: list[str] = Field(default_factory=list)


class ProgressEvent(BaseModel):
    node: str
    status: Literal["done", "warning", "error"]
    message: str


class AttemptPick(BaseModel):
    place_id: str
    name: str
    priority: int
    duration_min: int
    est_cost: float
    must_do: bool


class AttemptRecord(BaseModel):
    """What one pass through pick -> schedule -> validate chose and how it was judged."""

    attempt: int  # 1-based count of pick_places runs
    stage: Literal["validate", "after_drops"]
    picked: list[AttemptPick]
    unscheduled: list[Dropped]  # picks the scheduler could not fit
    violations: list[Violation]  # errors and warnings, exactly as the picker is shown them


class TripState(BaseModel):
    request: UserRequest
    city: GeocodeResult | None = None
    brief: Brief | None = None
    candidates: CandidateSet | None = None
    climate: ClimateSummary | None = None
    shortlist: list[ShortlistEntry] = Field(default_factory=list)
    stay: Stay | None = None
    matrix: TravelMatrix | None = None
    plan: list[DayPlan] = Field(default_factory=list)
    dropped: list[Dropped] = Field(default_factory=list)  # scheduler's drops, latest attempt
    violations: list[Violation] = Field(default_factory=list)
    unmatched_must_dos: list[str] = Field(default_factory=list)
    texts: TripCopy | None = None
    attempts: int = 0  # how many times pick_places has run
    history: Annotated[list[AttemptRecord], operator.add] = Field(default_factory=list)
    progress: Annotated[list[ProgressEvent], operator.add] = Field(default_factory=list)
    # Per-date (earliest hotel departure, latest hotel return) overriding the pace window. Set by
    # the multi-city planner so a travel day only offers the hours around the transfer.
    day_windows: dict[date, tuple[time, time]] = Field(default_factory=dict)
    status: Status = "running"
