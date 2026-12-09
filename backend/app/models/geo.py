from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Profile = Literal["foot-walking", "driving-car", "cycling-regular"]
PROFILES: tuple[str, ...] = ("foot-walking", "driving-car", "cycling-regular")


class LatLon(BaseModel, frozen=True):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class GeocodeResult(BaseModel):
    lat: float
    lon: float
    name: str
    country_code: str | None = None
    timezone: str | None = None  # IANA name, e.g. "Asia/Kolkata"
    source: Literal["geoapify"] = "geoapify"
    fetched_at: datetime


class Photo(BaseModel):
    url: str  # ~800px rendition
    original_url: str
    author: str
    license: str  # e.g. "CC BY-SA 4.0"
    license_url: str | None = None
    source_url: str  # Commons file page, for attribution links
    source: Literal["wikimedia_commons"] = "wikimedia_commons"
    fetched_at: datetime


class TravelMatrix(BaseModel):
    """minutes[i][j] is travel time from points[i] to points[j]; None if unroutable."""

    profile: Profile
    minutes: list[list[float | None]]
    distance_m: list[list[float | None]]
    source: Literal["openrouteservice"] = "openrouteservice"
    fetched_at: datetime


class RouteGeometry(BaseModel):
    profile: Profile
    coordinates: list[tuple[float, float]]  # (lat, lon), ready for Leaflet
    distance_m: float
    duration_min: float
    source: Literal["openrouteservice"] = "openrouteservice"
    fetched_at: datetime


class Suggestion(BaseModel):
    """One autocomplete hit: something the traveller can pick as a destination or a must-do."""

    title: str  # "Jaipur" or "City Palace"
    subtitle: str | None = None  # "Rajasthan, India"
    lat: float
    lon: float
