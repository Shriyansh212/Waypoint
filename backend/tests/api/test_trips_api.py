"""The trip API: create, stream events (with replay), fetch the result. In memory, no sockets."""

import asyncio
import json
import re
from datetime import UTC, datetime

import pytest

from app.graph import GraphDeps
from app.main import app
from app.models.trip import TripEvent
from app.planner.llm import LLMUsage, current_node
from app.services.trip_runner import TripRunner
from app.store import trips
from tests.support.graph_fakes import (
    EIGHT,
    FakeLLM,
    brief,
    make_tools,
    pick,
    three_city_tools,
    writer,
)
from tests.support.http import JAR as http_jar
from tests.support.http import client as http_client

BODY = {
    "destination": "Jaipur",
    "start_date": "2026-12-07",
    "end_date": "2026-12-08",
    "interests": ["history", "food"],
}


class UsageLLM(FakeLLM):
    """FakeLLM that reports usage like the real clients, so per-node logging is exercised."""

    def __init__(self, on_usage, **handlers):
        super().__init__(**handlers)
        self.on_usage = on_usage

    async def generate_structured(self, prompt, schema, *, model=None):
        result = await super().generate_structured(prompt, schema, model=model)
        await self.on_usage(
            LLMUsage(
                node=current_node.get(),
                model=model or "m",
                input_tokens=1000,
                output_tokens=200,
                cache_creation_tokens=50,
                cost_usd=0.01,
                cost_source="reported",
            )
        )
        return result


def deps_factory(multi_city=False, **handlers):
    def make(trip_id, emit, on_usage):
        llm = UsageLLM(
            on_usage,
            **(handlers or {"BriefDraft": brief, "PickDraft": pick(*EIGHT), "WriterDraft": writer}),
        )
        return GraphDeps(
            llm=llm,
            tools=(three_city_tools() if multi_city else make_tools())[0],
            emit=emit,
            schedule_time_limit_s=1,
        )

    return make


@pytest.fixture
def api(fake_db, settings):
    app.state.db = fake_db
    app.state.settings = settings
    app.state.tasks = set()
    app.state.sse_poll_seconds = 0.01
    app.state.trip_runner = TripRunner(fake_db, settings, deps_factory())
    return app


client = http_client  # one browser: cookies persist between calls (see tests/support/http.py)


async def create_and_finish(**body_overrides) -> str:
    async with client() as http:
        response = await http.post("/api/trips", json={**BODY, **body_overrides})
        assert response.status_code == 202
        trip_id = response.json()["id"]
        await asyncio.gather(*app.state.tasks)
    return trip_id


def parse_sse(text: str) -> list[dict]:
    events = []
    for block in text.strip().split("\n\n"):
        if block.startswith(":"):
            continue
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        events.append({**fields, "data": json.loads(fields["data"])})
    return events


# ---- POST /api/trips ----------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"destination": "Jaipur"},  # no dates
        {"start_date": "2026-12-07", "end_date": "2026-12-08"},  # nowhere to go
        {**BODY, "end_date": "2026-12-01"},  # ends before it starts
        {**BODY, "end_date": "2027-02-01"},  # longer than the limit
        {**BODY, "budget": -5},
    ],
)
def test_invalid_requests_are_rejected_before_anything_starts(run_async, api, body):
    async def go():
        async with client() as http:
            return await http.post("/api/trips", json=body)

    response = run_async(go())

    assert response.status_code == 422
    assert not api.state.tasks and not api.state.db["trips"].docs


def test_create_returns_an_id_and_stores_the_trip(run_async, api):
    async def go():
        trip_id = await create_and_finish()
        return trip_id, await trips.get_trip(api.state.db, trip_id)

    trip_id, doc = run_async(go())

    assert len(trip_id) == 16 and doc["_id"] == trip_id
    assert doc["request"]["destination"] == "Jaipur" and doc["status"] == "complete"


# ---- GET /api/trips/{id}/events -----------------------------------------------


def test_event_stream_has_a_start_and_finish_for_every_node_and_ends(run_async, api):
    async def go():
        trip_id = await create_and_finish()
        async with client() as http:
            return (await http.get(f"/api/trips/{trip_id}/events")).text

    events = parse_sse(run_async(go()))

    progress = [e for e in events if e["event"] == "progress"]
    ids = [int(e["id"]) for e in progress]
    assert ids == sorted(ids) == list(range(1, len(ids) + 1))  # gapless, in order
    assert events[-1]["event"] == "end" and events[-1]["data"] == {"status": "complete"}

    by_node = {}
    for e in progress:
        by_node.setdefault(e["data"]["node"], []).append(e["data"]["phase"])
    for node in (
        "parse_request",
        "research",
        "find_places",
        "climate",
        "pick_places",
        "choose_stay",
        "schedule",
        "validate",
        "add_routes",
        "write",
    ):
        assert by_node[node][0] == "start" and by_node[node][-1] == "done", node

    messages = [e["data"]["message"] for e in progress]
    assert "Found 10 places" in messages
    assert any(m.startswith("Scheduled 2 days") for m in messages)
    assert any(re.match(r"\d+ checks passed", m) for m in messages)
    assert progress[-1]["data"]["node"] == "trip" and "Claude calls" in messages[-1]


def test_a_refreshed_page_replays_events_and_can_resume(run_async, api):
    async def go():
        trip_id = await create_and_finish()
        async with client() as http:
            full = (await http.get(f"/api/trips/{trip_id}/events")).text
            after = (await http.get(f"/api/trips/{trip_id}/events", params={"after": 5})).text
            header = (
                await http.get(f"/api/trips/{trip_id}/events", headers={"Last-Event-ID": "5"})
            ).text
        return full, after, header

    full, after, header = run_async(go())

    all_ids = [e["id"] for e in parse_sse(full) if e["event"] == "progress"]
    assert [e["id"] for e in parse_sse(after) if e["event"] == "progress"] == all_ids[5:]
    assert after == header  # browsers reconnect with Last-Event-ID


def test_stream_follows_a_running_trip_until_it_finishes(run_async, api, fake_db):
    async def go():
        now = datetime.now(UTC)
        await trips.create_trip(fake_db, "live", {"destination": "X"}, now)
        await trips.append_event(
            fake_db,
            "live",
            TripEvent(
                seq=1,
                node="parse_request",
                phase="start",
                message="Reading your request",
                at=now.isoformat(),
            ),
            now,
        )
        async with client() as http:
            reader = asyncio.create_task(http.get("/api/trips/live/events"))
            await asyncio.sleep(0.05)
            assert not reader.done()  # still open: the trip is running
            await trips.append_event(
                fake_db,
                "live",
                TripEvent(
                    seq=2,
                    node="trip",
                    phase="done",
                    message="Your trip is ready",
                    at=now.isoformat(),
                ),
                now,
            )
            await trips.finish_trip(fake_db, "live", "complete", None, None, now)
            return (await asyncio.wait_for(reader, 2)).text

    events = parse_sse(run_async(go()))

    assert [e["event"] for e in events] == ["progress", "progress", "end"]


def test_unknown_trip_is_404(run_async, api):
    async def go():
        async with client() as http:
            return [(await http.get(f"/api/trips/nope{p}")).status_code for p in ("", "/events")]

    assert run_async(go()) == [404, 404]


# ---- GET /api/trips/{id} ------------------------------------------------------


def test_final_trip_has_plan_checks_sources_and_usage(run_async, api):
    async def go():
        trip_id = await create_and_finish()
        async with client() as http:
            return (await http.get(f"/api/trips/{trip_id}")).json()

    trip = run_async(go())

    assert trip["status"] == "complete" and trip["error"] is None
    result = trip["result"]
    assert sum(len(d["stops"]) for d in result["days"]) == 8
    assert all(d["route"] for d in result["days"] if d["stops"])  # routes saved on each DayPlan
    checks = result["checks"]
    assert checks["failed"] == 0 and checks["passed"] == checks["total"] > 0
    assert all(i["severity"] == "warning" for i in checks["items"])  # only "unverified hours"
    assert result["estimated_cost_usd"] == 40.0  # 8 places x $5 estimates
    assert any("wikivoyage.org" in s["url"] for s in result["sources"])
    assert result["texts"]["packing_list"] and result["stay"]["links"]
    # usage: per node, from every Claude response
    usage = trip["usage"]
    nodes = {n["node"]: n for n in usage["by_node"]}
    assert set(nodes) == {"research", "pick_places", "write"}
    assert usage["calls"] == 3 and usage["input_tokens"] == 3000 and usage["output_tokens"] == 600
    assert usage["cost_usd"] == pytest.approx(0.03) and "claude CLI" in usage["cost_basis"]
    assert len(trip["usage_calls"]) == 3


def test_a_crash_is_reported_generically_and_never_leaks_internals(run_async, api, fake_db):
    def boom(trip_id, emit, on_usage):
        raise RuntimeError("secret connection string mongodb://user:pw@host")

    api.state.trip_runner = TripRunner(fake_db, api.state.settings, boom)

    async def go():
        trip_id = await create_and_finish()
        async with client() as http:
            body = (await http.get(f"/api/trips/{trip_id}")).text
            stream = (await http.get(f"/api/trips/{trip_id}/events")).text
        return body, stream

    body, stream = run_async(go())

    assert "secret" not in body and "secret" not in stream
    assert json.loads(body)["status"] == "failed"
    assert json.loads(body)["error"] == "Planning failed unexpectedly."
    assert parse_sse(stream)[-1]["data"] == {"status": "failed"}


def test_needs_user_input_still_returns_a_result(run_async, api, fake_db):
    api.state.trip_runner = TripRunner(
        fake_db,
        api.state.settings,
        deps_factory(BriefDraft=brief, PickDraft=pick("City Palace"), WriterDraft=writer),
    )

    async def go():
        trip_id = await create_and_finish(must_do=["Weekend Fort"])  # closed Mon-Tue
        async with client() as http:
            return (await http.get(f"/api/trips/{trip_id}")).json()

    trip = run_async(go())

    assert trip["status"] == "needs_user_input"
    codes = [i["code"] for i in trip["result"]["checks"]["items"]]
    assert "MUST_DO_MISSING" in codes and trip["result"]["checks"]["failed"] >= 1


# ---- store --------------------------------------------------------------------


def test_interrupted_trips_are_failed_on_startup(run_async, fake_db):
    async def go():
        now = datetime.now(UTC)
        await trips.create_trip(fake_db, "a", {}, now)
        await trips.create_trip(fake_db, "b", {}, now)
        await trips.finish_trip(fake_db, "b", "complete", None, None, now)
        n = await trips.mark_interrupted(fake_db, now)
        return n, await trips.get_trip(fake_db, "a"), await trips.get_trip(fake_db, "b")

    n, a, b = run_async(go())

    assert n == 1 and a["status"] == "failed" and "restarted" in a["error"]
    assert b["status"] == "complete"


def test_scheduled_places_get_licensed_photos_and_a_failure_does_not_fail_the_trip(
    run_async, api, fake_db
):
    from app.models.geo import Photo

    async def fetcher(places, *, db, settings):
        return {
            p.id: Photo(
                url="https://upload.wikimedia.org/x.jpg",
                original_url="https://upload.wikimedia.org/o.jpg",
                author="A. Photographer",
                license="CC BY-SA 4.0",
                source_url="https://commons.wikimedia.org/wiki/File:x.jpg",
                fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
            )
            for p in places[:2]
        }

    async def broken(places, *, db, settings):
        raise RuntimeError("commons is down")

    async def go(photo_fetcher):
        api.state.trip_runner = TripRunner(
            fake_db, api.state.settings, deps_factory(), photo_fetcher
        )
        trip_id = await create_and_finish()
        async with client() as http:
            return (await http.get(f"/api/trips/{trip_id}")).json()

    with_photos = run_async(go(fetcher))
    without = run_async(go(broken))

    photos = [p["photo"] for p in with_photos["result"]["places"] if p["photo"]]
    assert len(photos) == 2 and photos[0]["author"] == "A. Photographer"
    assert any(s["name"].startswith("Photos") for s in with_photos["result"]["sources"])
    assert without["status"] == "complete"
    assert all(p["photo"] is None for p in without["result"]["places"])


# ---- share links ----------------------------------------------------------------


def test_share_link_gives_a_read_only_view_without_private_data(run_async, api):
    async def go():
        trip_id = await create_and_finish(budget=500)
        # free text is private; store it directly (sending it would need a parsing LLM call)
        api.state.db["trips"].docs[trip_id]["request"]["free_text"] = "honeymoon, we hate crowds"
        async with client() as http:
            first = await http.post(f"/api/trips/{trip_id}/share")
            again = await http.post(f"/api/trips/{trip_id}/share")
            shared = await http.get(f"/api/shared/{first.json()['share_id']}")
            own = await http.get(f"/api/trips/{trip_id}")
        return trip_id, first, again, shared, own

    trip_id, first, again, shared, own = run_async(go())

    share_id = first.json()["share_id"]
    assert first.status_code == 200 and len(share_id) == 12
    assert again.json()["share_id"] == share_id  # sharing twice does not change the link
    assert own.json()["share_id"] == share_id
    body = shared.json()
    assert shared.status_code == 200 and body["status"] == "complete"
    assert len(body["result"]["days"]) == 2 and body["request"]["budget"] == 500
    # the plan is public; usage, debug data, the trip id and free text are not
    for key in ("usage", "usage_calls", "id", "error", "event_count"):
        assert key not in body
    assert "attempts" not in body["result"] and "geoapify_credits" not in body["result"]
    assert "free_text" not in body["request"]
    assert trip_id not in shared.text and "honeymoon" not in shared.text


def test_unknown_or_revoked_links_are_404_and_unfinished_trips_cannot_be_shared(run_async, api):
    async def go():
        trip_id = await create_and_finish()
        async with client() as http:
            share_id = (await http.post(f"/api/trips/{trip_id}/share")).json()["share_id"]
            revoked = await http.delete(f"/api/trips/{trip_id}/share")
            after = await http.get(f"/api/shared/{share_id}")
            fresh = await http.post(f"/api/trips/{trip_id}/share")
            unknown = await http.get("/api/shared/nope")
            missing = await http.post("/api/trips/0000000000000000/share")
            mine = http_jar.get("wp_anon")  # the unfinished trip is this browser's own
            await trips.create_trip(api.state.db, "running1", BODY, datetime.now(UTC), anon_id=mine)
            running = await http.post("/api/trips/running1/share")
        return share_id, revoked, after, fresh, unknown, missing, running

    share_id, revoked, after, fresh, unknown, missing, running = run_async(go())

    assert revoked.status_code == 204 and after.status_code == 404
    assert fresh.status_code == 200 and fresh.json()["share_id"] != share_id  # a new link
    assert unknown.status_code == 404 and missing.status_code == 404
    assert running.status_code == 409


def test_multi_city_request_is_validated(run_async):
    legs = [{"city": "Jaipur", "nights": 2}, {"city": "Agra", "nights": 2}]
    ok = {"start_date": "2027-02-09", "interests": ["history"], "legs": legs}

    async def post(body):
        async with client() as c:
            return await c.post("/api/trips", json=body)

    bad_one = run_async(post({**ok, "legs": legs[:1]}))
    assert bad_one.status_code == 422 and "at least two cities" in bad_one.text
    same = run_async(post({**ok, "legs": [legs[0], legs[0]]}))
    assert same.status_code == 422
    wrong_end = run_async(post({**ok, "end_date": "2027-02-20"}))
    assert wrong_end.status_code == 422 and "2027-02-13" in wrong_end.text
    no_start = run_async(post({"interests": ["history"], "legs": legs}))
    assert no_start.status_code == 422


def test_a_multi_city_trip_is_stored_with_legs_and_transfers(run_async, fake_db, settings):
    app.state.db, app.state.settings, app.state.tasks = fake_db, settings, set()
    app.state.trip_runner = TripRunner(fake_db, settings, deps_factory(multi_city=True))
    legs = [{"city": c, "nights": 1} for c in ("Jaipur", "Agra", "Delhi")]

    async def go():
        trip_id = await create_and_finish(
            destination=None, start_date="2026-12-07", legs=legs, end_date=None
        )
        async with client() as http:
            return (await http.get(f"/api/trips/{trip_id}")).json()

    doc = run_async(go())
    assert doc["status"] == "complete"
    result = doc["result"]
    assert [leg["city"] for leg in result["legs"]] == ["Jaipur", "Agra", "Delhi"]
    assert len(result["transfers"]) == 2 and result["transfers"][0]["chosen_mode"] == "road"
    assert doc["request"]["end_date"] == "2026-12-10"  # derived: 3 nights from the 7th

    async def shared():
        async with client() as http:
            share = (await http.post(f"/api/trips/{doc['id']}/share")).json()["share_id"]
            return (await http.get(f"/api/shared/{share}")).json()

    public = run_async(shared())
    assert len(public["result"]["legs"]) == 3 and len(public["request"]["legs"]) == 3
    # debug fields never leave the server, in the merged result or in any city's result
    assert "attempts" not in public["result"] and "geoapify_credits" not in public["result"]
    assert all("attempts" not in leg for leg in public["result"]["legs"])
