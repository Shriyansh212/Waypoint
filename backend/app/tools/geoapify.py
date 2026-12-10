import logging
import re
from datetime import datetime
from typing import Any

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.models.geo import GeocodeResult, Suggestion
from app.models.place import HoursConfidence, HoursFields, HoursParseStatus, Place, PlaceDetails
from app.tools._http import (
    NotFoundError,
    client_scope,
    now,
    request_json,
    require_key,
    resolve_settings,
)
from app.tools.credits import (
    DETAILS_CREDITS,
    GEOCODE_CREDITS,
    CreditLedger,
    places_credits,
)
from app.tools.opening_hours import parse_opening_hours
from app.tools.wikimedia import parse_commons_file, parse_wikipedia_tag

logger = logging.getLogger(__name__)

GEOCODE_URL = "https://api.geoapify.com/v1/geocode/search"
AUTOCOMPLETE_URL = "https://api.geoapify.com/v1/geocode/autocomplete"
PLACES_URL = "https://api.geoapify.com/v2/places"
DETAILS_URL = "https://api.geoapify.com/v2/place-details"

PLACE_ID_PREFIX = "geoapify:"
_QID = re.compile(r"Q\d+")


async def geocode(
    city: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
    ledger: CreditLedger | None = None,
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
    if ledger:
        ledger.record("geoapify.geocode", GEOCODE_CREDITS, text=city)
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


async def autocomplete(
    text: str,
    *,
    cities_only: bool = False,
    near: tuple[float, float] | None = None,
    radius_m: int = 30_000,
    limit: int = 6,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
    ledger: CreditLedger | None = None,
) -> list[Suggestion]:
    """Type-ahead suggestions. With `cities_only` they are cities (destinations); with `near`
    (lat, lon) they are restricted to a circle around it (a must-do inside the chosen city)."""
    if not 1 <= limit <= 20:
        raise ValueError("limit must be between 1 and 20")
    settings = resolve_settings(settings)
    key = require_key(settings.geoapify_key, "GEOAPIFY_KEY")
    params: dict[str, Any] = {"text": text, "limit": limit, "format": "json", "apiKey": key}
    if cities_only:
        params["type"] = "city"
    if near is not None:
        lat, lon = near
        params["filter"] = f"circle:{lon},{lat},{radius_m}"
        params["bias"] = f"proximity:{lon},{lat}"
    async with client_scope(client, settings) as http:
        data = await request_json(
            http, "GET", AUTOCOMPLETE_URL, label="geoapify autocomplete", params=params
        )
    if ledger:
        ledger.record("geoapify.autocomplete", GEOCODE_CREDITS, text=text)
    suggestions: list[Suggestion] = []
    for r in data.get("results") or []:
        if r.get("lat") is None or r.get("lon") is None:
            continue
        title = next(
            (
                t
                for k in ("name", "address_line1", "city", "formatted")
                if (t := _clean_name(r.get(k)))
            ),
            None,
        )
        if not title:
            continue
        subtitle = r.get("address_line2") or r.get("formatted")
        suggestions.append(
            Suggestion(
                title=title,
                subtitle=None if subtitle == title else subtitle,
                lat=r["lat"],
                lon=r["lon"],
            )
        )
    return suggestions


async def search_places(
    lat: float,
    lon: float,
    categories: list[str],
    limit: int = 20,
    *,
    radius_m: int = 5000,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
    ledger: CreditLedger | None = None,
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
    features = data.get("features", [])
    if ledger:
        ledger.record(
            "geoapify.places",
            places_credits(len(features)),
            categories=categories,
            results=len(features),
            limit=limit,
        )
    fetched_at = now()
    places = (_to_place(feature, fetched_at) for feature in features)
    return [place for place in places if place is not None]


async def place_details(
    place_id: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
    ledger: CreditLedger | None = None,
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
    if ledger:
        ledger.record("geoapify.place_details", DETAILS_CREDITS, place_id=bare_id)
    hours_raw = website = None
    refs: dict[str, str | None] = {"wikidata_id": None, "wikipedia": None, "commons_file": None}
    for feature in data.get("features", []):
        props = feature.get("properties", {})
        raw_tags = _raw_tags(props)
        hours_raw = hours_raw or props.get("opening_hours") or raw_tags.get("opening_hours")
        website = website or _website(props, raw_tags)
        found = _media_refs(props, raw_tags)
        refs = {key: refs[key] or found[key] for key in refs}
    return PlaceDetails(
        id=f"{PLACE_ID_PREFIX}{bare_id}",
        fetched_at=now(),
        website=website,
        **refs,
        **_hours_fields(hours_raw).model_dump(),
    )


def _to_place(feature: dict[str, Any], fetched_at: datetime) -> Place | None:
    props = feature.get("properties", {})
    place_id, name = props.get("place_id"), _clean_name(props.get("name"))
    if not place_id or not name:
        return None
    raw_tags = _raw_tags(props)
    lat, lon = props.get("lat"), props.get("lon")
    if lat is None or lon is None:
        lon, lat = feature["geometry"]["coordinates"][:2]
    try:
        return Place(
            id=f"{PLACE_ID_PREFIX}{place_id}",
            fetched_at=fetched_at,
            name=name,
            lat=lat,
            lon=lon,
            address=props.get("formatted"),
            categories=props.get("categories", []),
            website=_website(props, raw_tags),
            **_media_refs(props, raw_tags),
            **_hours_fields(
                props.get("opening_hours") or raw_tags.get("opening_hours")
            ).model_dump(),
        )
    except ValidationError as exc:
        # One malformed feature (OpenStreetMap data is hand-typed) must not cost the whole city.
        logger.warning("skipping place %s: %s", place_id, exc.errors()[0]["msg"])
        return None


def _clean_name(raw: Any) -> str | None:
    """A place name as text. OSM has features named only by a number (a tram line, "113"), which
    Geoapify returns as a JSON number."""
    if isinstance(raw, bool) or not isinstance(raw, str | int | float):
        return None
    return str(raw).strip() or None


def _raw_tags(props: dict[str, Any]) -> dict[str, Any]:
    return (props.get("datasource") or {}).get("raw") or {}


def _website(props: dict[str, Any], raw_tags: dict[str, Any]) -> str | None:
    return props.get("website") or raw_tags.get("website") or raw_tags.get("contact:website")


def _wikidata(props: dict[str, Any], raw_tags: dict[str, Any]) -> str | None:
    candidate = (props.get("wiki_and_media") or {}).get("wikidata") or raw_tags.get("wikidata")
    return candidate if isinstance(candidate, str) and _QID.fullmatch(candidate) else None


def _wikipedia(props: dict[str, Any], raw_tags: dict[str, Any]) -> str | None:
    candidate = (props.get("wiki_and_media") or {}).get("wikipedia") or raw_tags.get("wikipedia")
    return candidate if isinstance(candidate, str) and parse_wikipedia_tag(candidate) else None


def _commons_file(props: dict[str, Any], raw_tags: dict[str, Any]) -> str | None:
    media = props.get("wiki_and_media") or {}
    for candidate in (raw_tags.get("wikimedia_commons"), media.get("image"), raw_tags.get("image")):
        name = parse_commons_file(candidate if isinstance(candidate, str) else None)
        if name:
            return name
    return None


def _media_refs(props: dict[str, Any], raw_tags: dict[str, Any]) -> dict[str, str | None]:
    return {
        "wikidata_id": _wikidata(props, raw_tags),
        "wikipedia": _wikipedia(props, raw_tags),
        "commons_file": _commons_file(props, raw_tags),
    }


def _hours_fields(raw: str | None) -> HoursFields:
    parsed = parse_opening_hours(raw)
    verified = parsed.status is HoursParseStatus.PARSED
    return HoursFields(
        opening_hours_raw=raw or None,
        opening_hours=parsed.hours,
        hours_parse_status=parsed.status,
        hours_confidence=HoursConfidence.VERIFIED if verified else HoursConfidence.UNKNOWN,
    )
