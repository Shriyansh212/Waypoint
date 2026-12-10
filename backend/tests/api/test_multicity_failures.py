"""Phase 11a: a multi-city trip when a service fails for one of its cities, or for the transfers."""

import asyncio

from app.tools._http import NotFoundError, ProviderError
from tests.api import test_failures as base
from tests.api.test_trips_api import client
from tests.support.graph_fakes import three_city_tools

api = base.api

BODY = {
    "start_date": "2026-12-07",
    "legs": [{"city": "Jaipur", "nights": 2}, {"city": "Agra", "nights": 2}],
}


async def _run(api, settings, tools):
    api.state.trip_runner = base._runner(api.state.db, settings, tools=tools)
    async with client() as http:
        created = await http.post("/api/trips", json=BODY)
        assert created.status_code == 202, created.text
        await asyncio.wait_for(asyncio.gather(*api.state.tasks), timeout=40)
        return (await http.get(f"/api/trips/{created.json()['id']}")).json()


def test_one_city_failing_fails_the_trip_and_says_so(run_async, api, settings):
    tools, _ = three_city_tools()
    real = tools.find_candidates

    async def find(city, interests):
        if "Agra" in city:
            raise ProviderError("geoapify places: HTTP 500 boom", status=500)
        return await real(city, interests)

    tools.find_candidates = find
    trip = run_async(_run(api, settings, tools))

    assert trip["status"] == "failed"
    assert trip["error"] and "places and map search" in trip["error"]
    assert "boom" not in trip["error"] and "HTTP" not in trip["error"]


def test_the_road_router_failing_only_loses_the_measured_road_time(run_async, api, settings):
    tools, _ = three_city_tools()

    async def down(a, b):
        raise ProviderError("ors directions: ReadTimeout")

    tools.city_route = down
    trip = run_async(_run(api, settings, tools))

    assert trip["status"] in {"complete", "needs_user_input"}
    transfer = trip["result"]["transfers"][0]
    assert transfer["options"]  # rail and flight estimates still offered
    assert all(o["estimated"] for o in transfer["options"])


def test_a_city_that_cannot_be_found_is_the_travellers_to_fix(run_async, api, settings):
    tools, _ = three_city_tools()

    async def nowhere(name):
        raise NotFoundError(f"geoapify geocode: no match for {name}")

    tools.resolve_city = nowhere
    trip = run_async(_run(api, settings, tools))

    assert trip["status"] == "needs_user_input"
    assert "Could not find a city" in trip["error"]


def test_the_geocoder_being_down_is_not_reported_as_a_city_not_found(run_async, api, settings):
    tools, _ = three_city_tools()

    async def down(name):
        raise ProviderError("geoapify geocode: HTTP 503", status=503)

    tools.resolve_city = down
    trip = run_async(_run(api, settings, tools))

    assert trip["status"] in {"failed", "needs_user_input"}
    assert trip["error"] and "Could not find a city" not in trip["error"]
    assert "try again" in trip["error"].lower()
