"""Input and output types for the deterministic scheduler.

Times of day are `datetime.time`; the scheduler works internally in whole minutes since
local midnight.
"""

from datetime import date, time
from enum import StrEnum

from pydantic import BaseModel, Field

from app.models.place import HoursConfidence, OpeningHours


class Hotel(BaseModel):
    id: str
    name: str = ""
    matrix_index: int = Field(ge=0)  # row/column of the hotel in the TravelMatrix


class ShortlistItem(BaseModel):
    """One place the picker wants scheduled."""

    place_id: str
    matrix_index: int = Field(ge=0)  # row/column of this place in the TravelMatrix
    duration_min: int = Field(gt=0)
    priority: int = Field(default=3, ge=1, le=5)  # 5 = most wanted; used for non-must-dos
    must_do: bool = False
    opening_hours: OpeningHours | None = None
    hours_confidence: HoursConfidence = HoursConfidence.UNKNOWN


class LunchRule(BaseModel):
    """Lunch must start no earlier than `window_start` and end no later than `window_end`."""

    window_start: time = time(12, 30)
    window_end: time = time(14, 30)
    duration_min: int = Field(default=45, gt=0)


class Stop(BaseModel):
    place_id: str
    arrive: time  # reached the place (previous departure + travel)
    start: time  # visit begins; later than `arrive` when waiting for opening or lunch
    depart: time  # visit ends
    travel_min_from_previous: int


class LunchBreak(BaseModel):
    start: time
    end: time


class DayPlan(BaseModel):
    date: date
    hotel_id: str
    hotel_depart: time
    hotel_return: time
    stops: list[Stop]
    lunch: LunchBreak | None = None
    travel_min: int  # total travel including hotel legs


class DropReason(StrEnum):
    CLOSED_ALL_DAYS = "closed_all_days"  # no trip day has a usable opening window
    NO_ROOM = "no_room"  # open on some day, but the optimiser could not fit it


class Dropped(BaseModel):
    place_id: str
    must_do: bool
    reason: DropReason


class Pace(StrEnum):
    RELAXED = "relaxed"
    MODERATE = "moderate"
    PACKED = "packed"


# Longest allowed day, hotel departure to hotel return, lunch and travel included.
MAX_DAY_MINUTES: dict[Pace, int] = {
    Pace.RELAXED: 8 * 60,
    Pace.MODERATE: 10 * 60,
    Pace.PACKED: 12 * 60,
}


class TripRequest(BaseModel):
    """What the validator needs to know about the traveller's request."""

    hotel: Hotel
    pace: Pace = Pace.MODERATE
    budget: float | None = None  # same currency as PlaceFacts.estimated_cost; None = no limit
    must_do_ids: list[str] = Field(default_factory=list)


class PlaceFacts(BaseModel):
    """Per-place facts the validator checks a plan against."""

    id: str
    name: str = ""
    matrix_index: int = Field(ge=0)
    opening_hours: OpeningHours | None = None
    hours_confidence: HoursConfidence = HoursConfidence.UNKNOWN
    estimated_cost: float | None = None  # an estimate, never a quoted price


class ViolationCode(StrEnum):
    CLOSED = "CLOSED"
    TRANSFER = "TRANSFER"
    DAY_TOO_LONG = "DAY_TOO_LONG"
    BUDGET = "BUDGET"
    MUST_DO_MISSING = "MUST_DO_MISSING"
    UNVERIFIED_HOURS = "UNVERIFIED_HOURS"
    UNKNOWN_PLACE = "UNKNOWN_PLACE"  # plan names a place we have no data for


class Severity(StrEnum):
    ERROR = "error"  # the plan is not acceptable
    WARNING = "warning"  # the plan stands, but the traveller should know


class Violation(BaseModel):
    code: ViolationCode
    severity: Severity
    item: str  # a place id, or "day:YYYY-MM-DD" / "trip" for whole-day and whole-trip rules
    message: str
    day: date | None = None
