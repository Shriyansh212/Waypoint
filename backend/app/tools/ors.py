import httpx

from app.config import Settings
from app.models.geo import PROFILES, LatLon, Profile, RouteGeometry, TravelMatrix
from app.tools._http import client_scope, now, request_json, require_key, resolve_settings

MAX_MATRIX_ELEMENTS = 3500  # ORS free-tier cap on origins x destinations per request
MAX_DIRECTIONS_WAYPOINTS = 50
SNAP_RADIUS_M = 1000  # how far a waypoint may be from a road and still be routed


def _check_profile(profile: str) -> None:
    if profile not in PROFILES:
        raise ValueError(f"unsupported profile {profile!r}; expected one of {PROFILES}")


def _headers(settings: Settings) -> dict[str, str]:
    return {"Authorization": require_key(settings.ors_key, "ORS_KEY")}


def _lonlat(points: list[LatLon]) -> list[list[float]]:
    return [[p.lon, p.lat] for p in points]  # ORS wants [lon, lat]


async def travel_matrix(
    points: list[LatLon],
    profile: Profile,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> TravelMatrix:
    """Pairwise travel times in minutes (and distances in metres) between all points."""
    _check_profile(profile)
    if not points:
        raise ValueError("points must not be empty")
    if len(points) ** 2 > MAX_MATRIX_ELEMENTS:
        raise ValueError(
            f"{len(points)} points is {len(points) ** 2} matrix elements; "
            f"the limit is {MAX_MATRIX_ELEMENTS} (max {int(MAX_MATRIX_ELEMENTS**0.5)} points)"
        )
    settings = resolve_settings(settings)
    headers = _headers(settings)
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "POST",
            f"{settings.ors_base_url}/v2/matrix/{profile}",
            label="ors matrix",
            headers=headers,
            json={"locations": _lonlat(points), "metrics": ["duration", "distance"], "units": "m"},
        )
    return TravelMatrix(
        profile=profile,
        minutes=[[_to_minutes(s) for s in row] for row in data["durations"]],
        distance_m=[[None if d is None else float(d) for d in row] for row in data["distances"]],
        fetched_at=now(),
    )


async def route_geometry(
    points: list[LatLon],
    profile: Profile,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
    snap_radius_m: int = SNAP_RADIUS_M,
) -> RouteGeometry:
    """The road route through the points in the given order, for drawing on a map.

    `snap_radius_m` is how far each point may be from a road. City centres need more than a
    place does (a centre can sit in a square or on a river bank).
    """
    _check_profile(profile)
    if not 2 <= len(points) <= MAX_DIRECTIONS_WAYPOINTS:
        raise ValueError(f"need between 2 and {MAX_DIRECTIONS_WAYPOINTS} points")
    settings = resolve_settings(settings)
    headers = _headers(settings)
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "POST",
            f"{settings.ors_base_url}/v2/directions/{profile}/geojson",
            label="ors directions",
            headers=headers,
            json={
                "coordinates": _lonlat(points),
                # Snap each waypoint to the nearest road within this distance. The default is
                # 350 m, and a place on water or a hilltop (Jal Mahal, Nahargah) has no road
                # that close, which fails the whole route.
                "radiuses": [snap_radius_m] * len(points),
            },
        )
    feature = data["features"][0]
    summary = feature["properties"]["summary"]
    return RouteGeometry(
        profile=profile,
        coordinates=[(lat, lon) for lon, lat, *_ in feature["geometry"]["coordinates"]],
        distance_m=summary["distance"],
        duration_min=summary["duration"] / 60,
        fetched_at=now(),
    )


def _to_minutes(seconds: float | None) -> float | None:
    return None if seconds is None else seconds / 60
