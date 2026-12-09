import re
from datetime import datetime
from typing import Any

import httpx

from app.config import Settings
from app.models.geo import GeocodeResult
from app.models.place import HoursConfidence, HoursFields, HoursParseStatus, Place, PlaceDetails
from app.tools._http import (
    NotFoundError,
    client_scope,
    now,
    request_json,
    require_key,
    resolve_settings,
)
from app.tools.opening_hours import parse_opening_hours

GEOCODE_URL = "https://api.geoapify.com/v1/geocode/search"
PLACES_URL = "https://api.geoapify.com/v2/places"
DETAILS_URL = "https://api.geoapify.com/v2/place-details"

PLACE_ID_PREFIX = "geoapify:"
_QID = re.compile(r"Q\d+")


async def geocode(
    city: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> GeocodeResult:
    """Resolve a free-text place name to coordinates. Raises NotFoundError if nothing matches."""
    settings = resolve_settings(settings)
    key = require_key(settings.geoapify_key, "GEOAPIFY_KEY")
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "GET",
            GEOCODE_URL,
            label="geoapify geocode",
            params={"text": city, "limit": 1, "format": "json", "apiKey": key},
        )
    results = data.get("results") or []
    if not results:
        raise NotFoundError(f"no geocoding result for {city!r}")
    top = results[0]
    timezone = top.get("timezone")
    return GeocodeResult(
        lat=top["lat"],
        lon=top["lon"],
        name=top.get("formatted") or top.get("city") or city,
        country_code=top.get("country_code"),
        timezone=timezone.get("name") if isinstance(timezone, dict) else None,
        fetched_at=now(),
    )


async def search_places(
    lat: float,
    lon: float,
    categories: list[str],
    limit: int = 20,
    *,
    radius_m: int = 5000,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> list[Place]:
    """Places of the given Geoapify categories within radius_m, nearest first.

    Unnamed features are dropped. Hours come from the OSM tags when present.
    """
    if not categories:
        raise ValueError("categories must not be empty")
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    settings = resolve_settings(settings)
    key = require_key(settings.geoapify_key, "GEOAPIFY_KEY")
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "GET",
            PLACES_URL,
            label="geoapify places",
            params={
                "categories": ",".join(categories),
                "filter": f"circle:{lon},{lat},{radius_m}",
                "bias": f"proximity:{lon},{lat}",
                "limit": limit,
                "apiKey": key,
            },
        )
    fetched_at = now()
    places = (_to_place(feature, fetched_at) for feature in data.get("features", []))
    return [place for place in places if place is not None]


async def place_details(
    place_id: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> PlaceDetails:
    """Opening hours, website and Wikidata id for one place (canonical or bare id)."""
    bare_id = place_id.removeprefix(PLACE_ID_PREFIX)
    settings = resolve_settings(settings)
    key = require_key(settings.geoapify_key, "GEOAPIFY_KEY")
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "GET",
            DETAILS_URL,
            label="geoapify place-details",
            params={"id": bare_id, "features": "details", "apiKey": key},
        )
    hours_raw = website = wikidata_id = None
    for feature in data.get("features", []):
        props = feature.get("properties", {})
        raw_tags = _raw_tags(props)
        hours_raw = hours_raw or props.get("opening_hours") or raw_tags.get("opening_hours")
        website = website or _website(props, raw_tags)
        wikidata_id = wikidata_id or _wikidata(props, raw_tags)
    return PlaceDetails(
        id=f"{PLACE_ID_PREFIX}{bare_id}",
        fetched_at=now(),
        website=website,
        wikidata_id=wikidata_id,
        **_hours_fields(hours_raw).model_dump(),
    )


def _to_place(feature: dict[str, Any], fetched_at: datetime) -> Place | None:
    props = feature.get("properties", {})
    place_id, name = props.get("place_id"), props.get("name")
    if not place_id or not name:
        return None
    raw_tags = _raw_tags(props)
    lat, lon = props.get("lat"), props.get("lon")
    if lat is None or lon is None:
        lon, lat = feature["geometry"]["coordinates"][:2]
    return Place(
        id=f"{PLACE_ID_PREFIX}{place_id}",
        fetched_at=fetched_at,
        name=name,
        lat=lat,
        lon=lon,
        address=props.get("formatted"),
        categories=props.get("categories", []),
        website=_website(props, raw_tags),
        wikidata_id=_wikidata(props, raw_tags),
        **_hours_fields(props.get("opening_hours") or raw_tags.get("opening_hours")).model_dump(),
    )


def _raw_tags(props: dict[str, Any]) -> dict[str, Any]:
    return (props.get("datasource") or {}).get("raw") or {}


def _website(props: dict[str, Any], raw_tags: dict[str, Any]) -> str | None:
    return props.get("website") or raw_tags.get("website") or raw_tags.get("contact:website")


def _wikidata(props: dict[str, Any], raw_tags: dict[str, Any]) -> str | None:
    candidate = (props.get("wiki_and_media") or {}).get("wikidata") or raw_tags.get("wikidata")
    return candidate if isinstance(candidate, str) and _QID.fullmatch(candidate) else None


def _hours_fields(raw: str | None) -> HoursFields:
    parsed = parse_opening_hours(raw)
    verified = parsed.status is HoursParseStatus.PARSED
    return HoursFields(
        opening_hours_raw=raw or None,
        opening_hours=parsed.hours,
        hours_parse_status=parsed.status,
        hours_confidence=HoursConfidence.VERIFIED if verified else HoursConfidence.UNKNOWN,
    )
