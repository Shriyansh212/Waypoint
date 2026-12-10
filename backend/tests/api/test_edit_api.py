"""Editing a finished plan: PATCH /items, undo and history. In memory, no LLM calls."""

from datetime import UTC, date, datetime

import pytest

from app.main import app
from app.services.trip_editor import TripEditor
from app.services.trip_runner import TripRunner
from app.store import trips
from tests.api.test_trips_api import client, create_and_finish, deps_factory
from tests.support import http
from tests.support.graph_fakes import EIGHT, brief, pick, writer


@pytest.fixture
def editable(fake_db, settings):
    app.state.db = fake_db
    app.state.settings = settings
    app.state.tasks = set()
    app.state.sse_poll_seconds = 0.01
    app.state.trip_runner = TripRunner(fake_db, settings, deps_factory())
    app.state.trip_editor = TripEditor(fake_db, time_limit_s=1, probe_limit_s=1)
    return app


def stops_by_day(result):
    return [[s["place_id"] for s in d["stops"]] for d in result["days"]]


async def get(trip_id):
    async with client() as http:
        return (await http.get(f"/api/trips/{trip_id}")).json()


async def patch(trip_id, *ops):
    async with client() as http:
        return await http.patch(f"/api/trips/{trip_id}/items", json={"operations": list(ops)})


def test_a_new_trip_is_editable_and_has_no_history(editable, run_async):
    async def go():
        return await get(await create_and_finish())

    doc = run_async(go())
    assert doc["editable"] is True and doc["version_count"] == 0 and doc["pins"] == {}
    assert "plan_data" not in doc and "versions" not in doc  # kept private and out of reads


def test_move_a_stop_to_another_day_without_calling_the_llm(editable, run_async):
    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        mover = stops_by_day(before["result"])[0][0]
        calls_before = len(before["usage_calls"])
        response = await patch(trip_id, {"op": "move", "place_id": mover, "day": 2})
        return mover, before, response, await get(trip_id), calls_before

    mover, before, response, after, calls_before = run_async(go())
    assert response.status_code == 200
    days = stops_by_day(after["result"])
    assert mover in days[1] and mover not in days[0]
    # every other stop keeps its day: an edit does not reshuffle the trip
    old = stops_by_day(before["result"])
    assert set(days[0]) == set(old[0]) - {mover} and set(days[1]) == set(old[1]) | {mover}
    assert after["version_count"] == 1
    assert len(after["usage_calls"]) == calls_before  # re-ran schedule + validate only
    assert after["result"]["checks"]["failed"] == 0
    # times were recomputed: the new day starts at the hotel and every stop has a time
    assert all(s["start"] for d in after["result"]["days"] for s in d["stops"])


def test_move_to_a_position(editable, run_async):
    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        last = stops_by_day(before["result"])[0][-1]
        await patch(trip_id, {"op": "move", "place_id": last, "day": 1, "position": 1})
        return last, await get(trip_id)

    last, after = run_async(go())
    assert stops_by_day(after["result"])[0][0] == last


def test_remove_a_stop_then_undo_restores_the_plan_exactly(editable, run_async):
    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        victim = stops_by_day(before["result"])[1][0]
        response = await patch(trip_id, {"op": "remove", "place_id": victim})
        after = await get(trip_id)
        async with client() as http:
            undone = await http.post(f"/api/trips/{trip_id}/undo")
        return victim, before, response, after, undone

    victim, before, response, after, undone = run_async(go())
    assert response.status_code == 200
    assert all(victim not in day for day in stops_by_day(after["result"]))
    assert {"place_id": victim, "must_do": False, "reason": "removed_by_user"} in after["result"][
        "dropped"
    ]
    assert undone.status_code == 200
    restored = undone.json()
    assert restored["result"] == before["result"]
    assert restored["version_count"] == 0


def test_pin_a_time_and_keep_it_through_later_edits(editable, run_async):
    async def go():
        trip_id = await create_and_finish()
        first = await get(trip_id)
        pinned, other = stops_by_day(first["result"])[0][:2]
        r1 = await patch(trip_id, {"op": "pin", "place_id": pinned, "time": "11:30"})
        mid = await get(trip_id)
        await patch(trip_id, {"op": "move", "place_id": other, "day": 2})
        late = await get(trip_id)
        return pinned, r1, mid, late

    pinned, r1, mid, late = run_async(go())
    assert r1.status_code == 200
    assert mid["pins"] == {pinned: "11:30"}
    for doc in (mid, late):
        start = next(
            s["start"] for d in doc["result"]["days"] for s in d["stops"] if s["place_id"] == pinned
        )
        assert start == "11:30:00"
    assert late["version_count"] == 2


def test_unpin_removes_the_pin(editable, run_async):
    async def go():
        trip_id = await create_and_finish()
        pid = stops_by_day((await get(trip_id))["result"])[0][0]
        await patch(trip_id, {"op": "pin", "place_id": pid, "time": "12:00"})
        await patch(trip_id, {"op": "pin", "place_id": pid, "time": None})
        return await get(trip_id)

    assert run_async(go())["pins"] == {}


def test_history_lists_what_each_edit_replaced_and_undo_walks_back(editable, run_async):
    async def go():
        trip_id = await create_and_finish()
        ids = stops_by_day((await get(trip_id))["result"])
        await patch(trip_id, {"op": "move", "place_id": ids[0][0], "day": 2})
        await patch(trip_id, {"op": "remove", "place_id": ids[1][0]})
        async with client() as http:
            versions = (await http.get(f"/api/trips/{trip_id}/versions")).json()
            await http.post(f"/api/trips/{trip_id}/undo")
            await http.post(f"/api/trips/{trip_id}/undo")
            third = await http.post(f"/api/trips/{trip_id}/undo")
        return versions, third

    versions, third = run_async(go())
    assert [v["n"] for v in versions] == [1, 2]
    assert versions[0]["label"].startswith("Moved ") and versions[1]["label"].startswith("Removed ")
    assert third.status_code == 409 and "nothing to undo" in third.json()["detail"]


def test_an_edit_that_overfills_a_day_is_rejected_with_a_fix_and_saves_nothing(
    fake_db, settings, run_async
):
    # relaxed pace allows 3 stops a day; 6 stops over 2 days is full, so a 4th cannot fit
    app.state.db, app.state.settings, app.state.tasks = fake_db, settings, set()
    app.state.sse_poll_seconds = 0.01
    app.state.trip_runner = TripRunner(
        fake_db,
        settings,
        deps_factory(BriefDraft=brief, PickDraft=pick(*EIGHT[:6], priority=3), WriterDraft=writer),
    )
    app.state.trip_editor = TripEditor(fake_db, time_limit_s=1, probe_limit_s=1)

    async def go():
        trip_id = await create_and_finish(pace="relaxed")
        before = await get(trip_id)
        days = stops_by_day(before["result"])
        assert [len(d) for d in days] == [3, 3]
        mover = days[1][0]
        rejected = await patch(trip_id, {"op": "move", "place_id": mover, "day": 1})
        after = await get(trip_id)
        body = rejected.json()
        # the suggested fix really works: apply it together with the original edit
        fix = body["suggestions"][0]["operation"]
        applied = await patch(trip_id, fix, {"op": "move", "place_id": mover, "day": 1})
        return before, rejected, body, after, applied, await get(trip_id)

    before, rejected, body, after, applied, final = run_async(go())
    assert rejected.status_code == 409 and body["rejected"] is True
    assert body["problems"] and body["problems"][0]["day"] == 1
    assert "no room" in body["detail"].lower()
    assert body["suggestions"], "an overfull day should come with a way out"
    assert after["result"] == before["result"] and after["version_count"] == 0  # nothing saved
    assert applied.status_code == 200
    assert final["version_count"] == 1 and final["result"]["checks"]["failed"] == 0


def test_pinning_outside_opening_hours_is_rejected_as_closed(editable, run_async):
    async def go():
        trip_id = await create_and_finish()
        pid = stops_by_day((await get(trip_id))["result"])[0][0]
        return await patch(trip_id, {"op": "pin", "place_id": pid, "time": "23:00"})

    response = run_async(go())
    assert response.status_code == 409
    assert "closed" in response.json()["problems"][0]["message"]


@pytest.mark.parametrize(
    "op",
    [
        {"op": "remove", "place_id": "nope"},
        {"op": "move", "place_id": "{first}", "day": 9},
    ],
)
def test_nonsense_operations_are_422(editable, run_async, op):
    async def go():
        trip_id = await create_and_finish()
        first = stops_by_day((await get(trip_id))["result"])[0][0]
        body = {k: (first if v == "{first}" else v) for k, v in op.items()}
        return await patch(trip_id, body)

    assert run_async(go()).status_code == 422


def test_bad_request_bodies_are_validated(editable, run_async):
    async def go():
        trip_id = await create_and_finish()
        async with client() as http:
            empty = await http.patch(f"/api/trips/{trip_id}/items", json={"operations": []})
            unknown = await http.patch(
                f"/api/trips/{trip_id}/items", json={"operations": [{"op": "teleport"}]}
            )
            day0 = await http.patch(
                f"/api/trips/{trip_id}/items",
                json={"operations": [{"op": "move", "place_id": "x", "day": 0}]},
            )
            missing = await http.patch(
                "/api/trips/nope/items", json={"operations": [{"op": "remove", "place_id": "x"}]}
            )
        return empty, unknown, day0, missing

    empty, unknown, day0, missing = run_async(go())
    assert [r.status_code for r in (empty, unknown, day0)] == [422, 422, 422]
    assert missing.status_code == 404


def test_a_trip_planned_before_editing_existed_says_so(editable, run_async, fake_db):
    async def go():
        trip_id = await create_and_finish()
        fake_db["trips"].docs[trip_id].pop("plan_data")
        fake_db["trips"].docs[trip_id].pop("rev")
        pid = stops_by_day((await get(trip_id))["result"])[0][0]
        return await get(trip_id), await patch(trip_id, {"op": "remove", "place_id": pid})

    doc, response = run_async(go())
    assert doc["editable"] is False
    assert response.status_code == 409 and "Plan it again" in response.json()["detail"]


def test_an_unfinished_trip_cannot_be_edited(editable, run_async, fake_db):
    async def go():
        await trips.create_trip(
            fake_db, "t1", {"start_date": "2026-12-07"}, trips_now(), anon_id="me"
        )
        http.JAR.set("wp_anon", "me")  # this browser made it
        return await patch("t1", {"op": "remove", "place_id": "x"})

    assert run_async(go()).status_code == 409


def trips_now():
    return datetime.now(UTC)


def test_a_stale_write_is_refused(fake_db, run_async):
    async def go():
        await trips.create_trip(fake_db, "t1", {}, trips_now())
        await trips.finish_trip(
            fake_db, "t1", "complete", {"x": 1}, None, trips_now(), {"legs": []}
        )
        first = await trips.save_edit(
            fake_db, "t1", 0, {"result": {"x": 2}}, {"result": {"x": 1}}, 0, trips_now()
        )
        stale = await trips.save_edit(
            fake_db, "t1", 0, {"result": {"x": 3}}, {"result": {"x": 2}}, 1, trips_now()
        )
        return first, stale, await trips.get_trip(fake_db, "t1", full=True)

    first, stale, doc = run_async(go())
    assert first is True and stale is False
    assert doc["result"] == {"x": 2} and len(doc["versions"]) == 1 and doc["rev"] == 1


def test_editing_one_city_of_a_multi_city_trip(fake_db, settings, run_async):
    app.state.db, app.state.settings, app.state.tasks = fake_db, settings, set()
    app.state.sse_poll_seconds = 0.01
    app.state.trip_runner = TripRunner(fake_db, settings, deps_factory(multi_city=True))
    app.state.trip_editor = TripEditor(fake_db, time_limit_s=1, probe_limit_s=1)
    legs = [{"city": c, "nights": 2} for c in ("Jaipur", "Agra")]

    async def go():
        trip_id = await create_and_finish(
            destination=None, start_date="2026-12-07", legs=legs, end_date=None
        )
        before = await get(trip_id)
        jaipur = before["result"]["legs"][0]
        first_day = next(d for d in jaipur["days"] if d["stops"])
        pid = first_day["stops"][0]["place_id"]
        other_day = next(d for d in jaipur["days"] if d["date"] != first_day["date"])
        number = (
            date.fromisoformat(other_day["date"])
            - date.fromisoformat(before["request"]["start_date"])
        ).days + 1
        moved = await patch(trip_id, {"op": "move", "place_id": pid, "day": number})
        into_agra = await patch(trip_id, {"op": "move", "place_id": pid, "day": 4})
        return before, pid, other_day["date"], moved, into_agra, await get(trip_id)

    before, pid, target_date, moved, into_agra, after = run_async(go())
    assert moved.status_code == 200
    leg0 = after["result"]["legs"][0]
    assert any(
        s["place_id"] == pid for d in leg0["days"] if d["date"] == target_date for s in d["stops"]
    )
    # the merged top-level view agrees with the city's own result, and Agra is untouched
    merged_stops = {s["place_id"] for d in after["result"]["days"] for s in d["stops"]}
    assert pid in merged_stops
    assert after["result"]["legs"][1] == before["result"]["legs"][1]
    assert after["result"]["transfers"] == before["result"]["transfers"]
    # a day that belongs to the next city is not a valid target for a Jaipur place
    assert into_agra.status_code == 422 and "city's days" in into_agra.json()["detail"]
