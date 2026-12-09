from datetime import datetime, time
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class HoursParseStatus(StrEnum):
    PARSED = "parsed"
    UNPARSED = "unparsed"  # a string exists but uses syntax we do not model
    MISSING = "missing"  # no opening_hours tag at all


class HoursConfidence(StrEnum):
    VERIFIED = "verified"
    OPEN_ACCESS_ASSUMED = "open_access_assumed"  # assigned later, by category
    UNKNOWN = "unknown"


class HoursWindow(BaseModel):
    """One opening interval on a weekday (Monday=0). Times are local to the place.

    `close_next_day` covers overnight windows and "24:00" (stored as 00:00 next day).
    """

    weekday: int = Field(ge=0, le=6)
    open: time
    close: time
    close_next_day: bool = False


class OpeningHours(BaseModel):
    """Weekly windows. A weekday with no window is closed.

    `ph_off` records an explicit "PH off" rule. Public holidays are not modelled, so
    consumers should treat it as a caveat rather than a checked constraint.
    """

    windows: list[HoursWindow]
    ph_off: bool = False


class HoursFields(BaseModel):
    opening_hours_raw: str | None = None
    opening_hours: OpeningHours | None = None
    hours_parse_status: HoursParseStatus = HoursParseStatus.MISSING
    hours_confidence: HoursConfidence = HoursConfidence.UNKNOWN


class MediaRefs(BaseModel):
    """Pointers from the OSM tags to a photo. Any one of them can yield a picture."""

    wikidata_id: str | None = None  # "Q2723395"
    wikipedia: str | None = None  # OSM form "lang:Title", e.g. "fr:Fort Nahargarh"
    commons_file: str | None = None  # a Wikimedia Commons file name, from an `image` tag


class Place(HoursFields, MediaRefs):
    id: str  # canonical "geoapify:<place_id>"
    source: Literal["geoapify"] = "geoapify"
    fetched_at: datetime
    name: str
    lat: float
    lon: float
    address: str | None = None
    categories: list[str] = Field(default_factory=list)
    website: str | None = None


class PlaceDetails(HoursFields, MediaRefs):
    id: str
    source: Literal["geoapify"] = "geoapify"
    fetched_at: datetime
    website: str | None = None
