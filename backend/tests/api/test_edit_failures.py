"""Phase 11a: the ways an edit can fail or degrade, and that an edit is always re-validated."""

import pytest

from app.main import app
from app.models.trip import TripResult
from app.services.plan_edit import PlanSnapshot, validate_plan
from app.services.trip_editor import TripEditor
from app.services.trip_runner import TripRunner
from app.store import cache
from app.tools._http import ProviderError
from tests.api.test_chat_edit import BEACH
from tests.api.test_edit_api import get, patch, stops_by_day
from tests.api.test_trips_api import create_and_finish, deps_factory
from tests.support.graph_fakes import haversine_matrix


def _editor(fake_db, settings, *, matrix=None, route=None):
    app.state.db = fake_db
    app.state.settings = settings
    app.state.tasks = set()
    app.state.sse_poll_seconds = 0.01
    app.state.trip_runner = TripRunner(fake_db, settings, deps_factory())
    app.state.trip_editor = TripEditor(
        fake_db, route_fn=route, time_limit_s=1, probe_limit_s=1, matrix_fn=matrix
    )


async def _ok_matrix(points):
    return haversine_matrix(points)


def test_every_edit_is_checked_again_by_the_validator_not_just_the_scheduler(
    fake_db, settings, run_async
):
    """After a move the stored checks equal a fresh, independent validation of the stored days."""
    _editor(fake_db, settings)

    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        mover = stops_by_day(before["result"])[0][0]
        assert (
            await patch(trip_id, {"op": "move", "place_id": mover, "day": 2})
        ).status_code == 200
        doc = await fake_db["trips"].find_one({"_id": trip_id})
        return doc

    doc = run_async(go())
    result = TripResult.model_validate(doc["result"])
    snapshot = PlanSnapshot.model_validate(doc["plan_data"]["legs"][0])
    # a validation that shares nothing with the scheduler: the stored days, the shortlist, the
    # opening hours and the travel matrix the plan was made with
    violations = validate_plan(snapshot, result.shortlist, result.days)
    assert [v for v in violations if v.severity.value == "error"] == []
    assert result.checks.failed == 0


@pytest.mark.parametrize(
    ("op", "status", "words"),
    [
        ({"op": "add", "place_id": "geoapify:nowhere", "day": 1}, 422, "unknown"),
        ({"op": "add", "place_id": "geoapify:beach1", "day": 9}, 422, "not one of this trip"),
        ({"op": "move", "place_id": "geoapify:nowhere", "day": 1}, 422, "not a scheduled stop"),
    ],
)
def test_edits_naming_things_that_are_not_there_are_refused_with_a_reason(
    fake_db, settings, run_async, op, status, words
):
    _editor(fake_db, settings, matrix=_ok_matrix)

    async def go():
        await cache.upsert_places(fake_db, [BEACH])
        trip_id = await create_and_finish()
        before = await fake_db["trips"].find_one({"_id": trip_id})
        response = await patch(trip_id, op)
        after = await fake_db["trips"].find_one({"_id": trip_id})
        return response, before, after

    response, before, after = run_async(go())

    assert response.status_code == status
    assert words in response.json()["detail"]
    assert after["rev"] == before["rev"] and after["result"] == before["result"]  # nothing saved


def test_adding_a_place_already_in_the_plan_is_refused(fake_db, settings, run_async):
    _editor(fake_db, settings, matrix=_ok_matrix)

    async def go():
        trip_id = await create_and_finish()
        present = stops_by_day((await get(trip_id))["result"])[0][0]
        return await patch(trip_id, {"op": "add", "place_id": present, "day": 2})

    response = run_async(go())
    assert response.status_code == 422 and "already in the plan" in response.json()["detail"]


def test_adding_when_travel_times_cannot_be_fetched_says_so_and_saves_nothing(
    fake_db, settings, run_async
):
    async def down(points):
        raise ProviderError("ors matrix: HTTP 500 upstream exploded", status=500)

    _editor(fake_db, settings, matrix=down)

    async def go():
        await cache.upsert_places(fake_db, [BEACH])
        trip_id = await create_and_finish()
        before = await fake_db["trips"].find_one({"_id": trip_id})
        response = await patch(trip_id, {"op": "add", "place_id": "geoapify:beach1", "day": 2})
        return response, before, await fake_db["trips"].find_one({"_id": trip_id})

    response, before, after = run_async(go())

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "Travel times are unavailable" in detail and "try again" in detail
    assert "exploded" not in detail and "HTTP 500" not in detail
    assert after["rev"] == before["rev"]


def test_adding_with_no_travel_time_service_configured_is_a_clear_refusal(
    fake_db, settings, run_async
):
    _editor(fake_db, settings, matrix=None)

    async def go():
        await cache.upsert_places(fake_db, [BEACH])
        trip_id = await create_and_finish()
        return await patch(trip_id, {"op": "add", "place_id": "geoapify:beach1", "day": 2})

    response = run_async(go())
    assert response.status_code == 409 and "not available" in response.json()["detail"]


def test_an_edit_still_lands_when_the_road_line_cannot_be_fetched(fake_db, settings, run_async):
    """A missing route only costs the map line on the changed day; the plan edit is saved."""

    async def no_route(points):
        raise ProviderError("ors directions: timeout")

    _editor(fake_db, settings, route=no_route)

    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        mover = stops_by_day(before["result"])[0][0]
        response = await patch(trip_id, {"op": "move", "place_id": mover, "day": 2})
        return mover, response, await get(trip_id)

    mover, response, after = run_async(go())

    assert response.status_code == 200
    assert mover in stops_by_day(after["result"])[1]
    assert after["result"]["days"][1]["route"] is None  # the changed day lost only its line
    assert after["result"]["checks"]["failed"] == 0


def test_undo_with_nothing_to_undo_is_a_clean_refusal(fake_db, settings, run_async):
    _editor(fake_db, settings)

    async def go():
        from tests.api.test_trips_api import client

        trip_id = await create_and_finish()
        async with client() as http:
            return await http.post(f"/api/trips/{trip_id}/undo")

    response = run_async(go())
    assert response.status_code in (404, 409, 422)
    assert response.json()["detail"]
