"""What the graph needs from the outside world, injected so tests can fake all of it."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings
from app.models.climate import ClimateSummary
from app.models.geo import GeocodeResult, LatLon, Profile, RouteGeometry, TravelMatrix
from app.models.place import Place
from app.models.wiki import WikiSection
from app.planner.llm import LLMClient
from app.services.candidates import CandidateSet, find_candidates
from app.store import cache
from app.tools import climate, geocode, route_geometry, search_places, travel_matrix
from app.tools._http import resolve_settings
from app.tools.openmeteo import for_month
from app.tools.wikivoyage import wikivoyage_sections

LODGING_CATEGORY = "accommodation.hotel"
LODGING_LIMIT = 30
CITY_SNAP_M = 5000  # a city centre may be this far from the nearest road
PROFILE_DRIVING: Profile = "driving-car"


@dataclass
class Tools:
    """The Phase 2 tools as plain async callables, already bound to their clients."""

    resolve_city: Callable[[str], Awaitable[GeocodeResult]]
    find_candidates: Callable[[str, list[str]], Awaitable[CandidateSet]]
    climate: Callable[[float, float, int], Awaitable[ClimateSummary]]
    search_lodging: Callable[[float, float], Awaitable[list[Place]]]
    travel_matrix: Callable[[list[LatLon], Profile], Awaitable[TravelMatrix]]
    route_geometry: Callable[[list[LatLon], Profile], Awaitable[RouteGeometry]]
    wikivoyage: Callable[[str], Awaitable[list[WikiSection]]]
    # Driving route between two city centres, for multi-city transfers; None where not provided.
    city_route: Callable[[LatLon, LatLon], Awaitable[RouteGeometry]] | None = None


# emit(node, phase, message); phase is "start", "done", "warning" or "error".
Emit = Callable[[str, str, str], Awaitable[None]]


@dataclass
class GraphDeps:
    llm: LLMClient
    tools: Tools
    schedule_time_limit_s: int = 5  # OR-Tools search budget per solve
    emit: Emit | None = None  # progress hook; the API stores and streams these events


def default_tools(
    db: AsyncDatabase,
    *,
    settings: Settings | None = None,
    client: httpx.AsyncClient | None = None,
    trip_id: str | None = None,
) -> Tools:
    settings = resolve_settings(settings)

    async def resolve_city(name: str) -> GeocodeResult:
        # Through the same Mongo city cache find_candidates uses, so the later
        # find_candidates call finds the city already cached and spends no second credit.
        key = cache.city_key(name)
        now = datetime.now(UTC)
        found = await cache.get_city(db, key, now)
        if found is None:
            found = await geocode(name, client=client, settings=settings)
            await cache.put_city(db, key, found, now)
        return found

    async def _find_candidates(city: str, interests: list[str]) -> CandidateSet:
        return await find_candidates(
            city, interests, db=db, client=client, settings=settings, trip_id=trip_id
        )

    async def _climate(lat: float, lon: float, month: int) -> ClimateSummary:
        # The ten-year archive is a big, slow request that Open-Meteo rate-limits per address
        # (live: it timed out for a shared host). Averages hardly change, so keep them.
        key = cache.climate_key(lat, lon)
        now = datetime.now(UTC)
        found = await cache.get_climate(db, key, now)
        if found is None:
            found = await climate(lat, lon, month, client=client, settings=settings)
            await cache.put_climate(db, key, found, now)
        return for_month(found, month)

    async def _lodging(lat: float, lon: float) -> list[Place]:
        return await search_places(
            lat, lon, [LODGING_CATEGORY], LODGING_LIMIT, client=client, settings=settings
        )

    async def _matrix(points: list[LatLon], profile: Profile) -> TravelMatrix:
        return await travel_matrix(points, profile, client=client, settings=settings)

    async def _route(points: list[LatLon], profile: Profile) -> RouteGeometry:
        return await route_geometry(points, profile, client=client, settings=settings)

    async def _city_route(a: LatLon, b: LatLon) -> RouteGeometry:
        return await route_geometry(
            [a, b], PROFILE_DRIVING, client=client, settings=settings, snap_radius_m=CITY_SNAP_M
        )

    async def _wikivoyage(city: str) -> list[WikiSection]:
        return await wikivoyage_sections(city, client=client, settings=settings)

    return Tools(
        resolve_city=resolve_city,
        find_candidates=_find_candidates,
        climate=_climate,
        search_lodging=_lodging,
        travel_matrix=_matrix,
        route_geometry=_route,
        wikivoyage=_wikivoyage,
        city_route=_city_route,
    )
