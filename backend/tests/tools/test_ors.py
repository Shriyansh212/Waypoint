import json

import httpx
import pytest

from app.config import Settings
from app.models.geo import LatLon
from app.tools import MissingApiKeyError, route_geometry, travel_matrix

POINTS = [
    LatLon(lat=26.9239, lon=75.8267),
    LatLon(lat=26.9258, lon=75.8236),
    LatLon(lat=26.9247, lon=75.8245),
    LatLon(lat=26.9855, lon=75.8513),
]


def serve(fixture_name, load_fixture, seen):
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=load_fixture(fixture_name))

    return handler


def test_matrix_converts_seconds_to_minutes_and_keeps_unroutable_as_none(
    run_async, make_client, settings, load_fixture
):
    seen = []

    async def go():
        async with make_client(serve("ors_matrix_foot.1.json", load_fixture, seen)) as client:
            return await travel_matrix(POINTS, "foot-walking", client=client, settings=settings)

    matrix = run_async(go())
    assert matrix.profile == "foot-walking"
    assert matrix.minutes[0][1] == pytest.approx(10.0)
    assert matrix.minutes[1][0] == pytest.approx(10.175)
    assert matrix.minutes[0][3] is None and matrix.distance_m[0][3] is None
    assert matrix.minutes[2][2] == 0
    assert matrix.distance_m[1][3] == 5000.0
    assert matrix.fetched_at.tzinfo is not None

    request = seen[0]
    assert request.method == "POST"
    assert request.url.host == "api.heigit.org"
    assert request.url.path == "/openrouteservice/v2/matrix/foot-walking"
    assert request.headers["Authorization"] == "test-key"
    body = json.loads(request.content)
    assert body["locations"][0] == [75.8267, 26.9239]  # [lon, lat]
    assert body["metrics"] == ["duration", "distance"]


def test_matrix_rejects_bad_input_before_any_request(run_async, settings):
    too_many = [LatLon(lat=0, lon=0)] * 60  # 3600 elements > 3500

    async def go(points, profile="foot-walking"):
        await travel_matrix(points, profile, settings=settings)

    with pytest.raises(ValueError, match="matrix elements"):
        run_async(go(too_many))
    with pytest.raises(ValueError):
        run_async(go([]))
    with pytest.raises(ValueError, match="unsupported profile"):
        run_async(go(POINTS, "flying"))


def test_matrix_allows_the_documented_maximum(run_async, make_client, settings):
    points = [LatLon(lat=0, lon=i / 100) for i in range(59)]  # 59^2 = 3481 <= 3500
    n = len(points)
    payload = {"durations": [[0.0] * n] * n, "distances": [[0.0] * n] * n}

    async def go():
        async with make_client(lambda r: httpx.Response(200, json=payload)) as client:
            return await travel_matrix(points, "driving-car", client=client, settings=settings)

    assert len(run_async(go()).minutes) == 59


def test_route_geometry_swaps_to_lat_lon_for_the_map(
    run_async, make_client, settings, load_fixture
):
    seen = []

    async def go():
        async with make_client(serve("ors_directions_foot.1.json", load_fixture, seen)) as client:
            return await route_geometry(
                POINTS[:2], "foot-walking", client=client, settings=settings
            )

    route = run_async(go())
    assert route.coordinates[0] == (26.9239, 75.8267)  # (lat, lon)
    assert route.coordinates[-1] == (26.9258, 75.8236)
    assert route.distance_m == 1700.5
    assert route.duration_min == pytest.approx(21.0)
    assert seen[0].url.path == "/openrouteservice/v2/directions/foot-walking/geojson"
    assert json.loads(seen[0].content)["coordinates"][0] == [75.8267, 26.9239]


def test_route_geometry_point_count_limits(run_async, settings):
    async def go(points):
        await route_geometry(points, "driving-car", settings=settings)

    with pytest.raises(ValueError):
        run_async(go(POINTS[:1]))
    with pytest.raises(ValueError):
        run_async(go([LatLon(lat=0, lon=0)] * 51))


def test_missing_ors_key(run_async):
    async def go():
        await travel_matrix(POINTS, "foot-walking", settings=Settings(_env_file=None, ors_key=""))

    with pytest.raises(MissingApiKeyError):
        run_async(go())


def test_route_geometry_asks_ors_to_snap_every_waypoint_generously(
    run_async, make_client, settings, load_fixture
):
    seen = []

    async def go():
        async with make_client(serve("ors_directions_foot.1.json", load_fixture, seen)) as client:
            await route_geometry(POINTS[:2], "foot-walking", client=client, settings=settings)

    run_async(go())

    # the default 350 m fails for places such as Jal Mahal that have no road that close
    assert json.loads(seen[0].content)["radiuses"] == [1000, 1000]
