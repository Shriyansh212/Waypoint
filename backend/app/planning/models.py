"""Input and output types for the deterministic scheduler.

Times of day are `datetime.time`; the scheduler works internally in whole minutes since
local midnight.
"""

from datetime import date, time
from enum import StrEnum

from pydantic import BaseModel, Field

from app.models.geo import RouteGeometry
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


class ItemConstraint(BaseModel):
    """Hard limits on one place, set by an edit. Every field left None is unconstrained.

    `day` fixes the date it is visited, `start` fixes the minute the visit begins (a pin),
    `position` its 1-based place in that day's order (needs `day`), and `required` stops the
    optimiser from dropping it to make room.
    """

    day: date | None = None
    start: time | None = None
    position: int | None = Field(default=None, ge=1)
    required: bool = False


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
    route: RouteGeometry | None = None  # road geometry for the map, added after validation


class DropReason(StrEnum):
    CLOSED_ALL_DAYS = "closed_all_days"  # no trip day has a usable opening window
    NO_ROOM = "no_room"  # open on some day, but the optimiser could not fit it
    REMOVED = "removed_by_user"  # taken out of the plan by the traveller


class Dropped(BaseModel):
    place_id: str
    must_do: bool
    reason: DropReason


class Pace(StrEnum):
    RELAXED = "relaxed"
    BALANCED = "balanced"
    PACKED = "packed"


# Longest allowed day, hotel departure to hotel return, lunch and travel included.
MAX_DAY_MINUTES: dict[Pace, int] = {
    Pace.RELAXED: 8 * 60,
    Pace.BALANCED: 10 * 60,
    Pace.PACKED: 12 * 60,
}


class TripRequest(BaseModel):
    """What the validator needs to know about the traveller's request."""

    hotel: Hotel
    pace: Pace = Pace.BALANCED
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
    TRANSFER_DAY = "TRANSFER_DAY"  # sightseeing inside the window of a city-to-city transfer


class Severity(StrEnum):
    ERROR = "error"  # the plan is not acceptable
    WARNING = "warning"  # the plan stands, but the traveller should know


class Violation(BaseModel):
    code: ViolationCode
    severity: Severity
    item: str  # a place id, or "day:YYYY-MM-DD" / "trip" for whole-day and whole-trip rules
    message: str
    day: date | None = None


# Stops per day by pace: (minimum, maximum). The picker is asked for this range and code
# enforces the maximum.
STOPS_PER_DAY: dict[Pace, tuple[int, int]] = {
    Pace.RELAXED: (3, 3),
    Pace.BALANCED: (4, 5),
    Pace.PACKED: (6, 6),
}

DAY_START = time(9, 0)
LATEST_DAY_END = time(20, 0)


def day_window_for(pace: Pace) -> tuple[time, time]:
    """Scheduler window for a pace: starts at 09:00 and is no longer than the pace's limit.

    Sizing the scheduler's day to the validator's DAY_TOO_LONG limit means scheduler output
    cannot trip that rule.
    """
    end = DAY_START.hour * 60 + MAX_DAY_MINUTES[pace]
    end = min(end, LATEST_DAY_END.hour * 60)
    return DAY_START, time(end // 60, end % 60)


# ---- city-to-city transfers (multi-city trips) --------------------------------------------


class TransferMode(StrEnum):
    ROAD = "road"
    RAIL = "rail"
    FLIGHT = "flight"


class TransferLink(BaseModel):
    label: str
    url: str


class TransferOption(BaseModel):
    """One way to get between two cities. Only road is measured; rail and flight are estimates."""

    mode: TransferMode
    minutes: (
        int  # door to door for flights (airport overhead included), station to station otherwise
    )
    distance_km: float
    estimated: bool  # False only for the OpenRouteService driving time
    basis: str  # what the number is, in words, for the UI
    links: list[TransferLink] = Field(default_factory=list)


class TransferItem(BaseModel):
    """A travel day: leave `from_city` at `depart`, reach `to_city` at `arrive`, on `date`.

    The times come from the fastest option (`chosen_mode`). On this date nothing may be
    scheduled between `depart` and `arrive`, and the day's sightseeing in each city must fit
    around them: that is what the TRANSFER_DAY rule checks.
    """

    date: date
    from_city: str
    to_city: str
    options: list[TransferOption]
    chosen_mode: TransferMode
    depart: time
    arrive: time
