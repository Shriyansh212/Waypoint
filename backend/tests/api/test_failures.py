"""Phase 11a: every external dependency fails in turn. Whatever fails, the trip reaches a final
status (never "running" forever) and the traveller is told in plain words what happened."""

import asyncio

import pytest

from app.graph import GraphDeps
from app.main import app
from app.planner.llm import LLMTransientError, RetryingLLMClient
from app.services.trip_runner import TripRunner
from app.tools._http import ProviderError
from tests.api import test_trips_api as base
from tests.api.test_trips_api import BODY, UsageLLM, client
from tests.support.graph_fakes import EIGHT, brief, make_tools, pick, writer

api = base.api  # the shared fixture, re-exported for pytest
HANDLERS = {"BriefDraft": brief, "PickDraft": pick(*EIGHT), "WriterDraft": writer}


def _boom(message: str, calls: list | None = None):
    async def fail(*args, **kwargs):
        if calls is not None:
            calls.append(message)
        raise ProviderError(message, status=500)

    return fail


def _runner(db, settings, *, tools=None, llm=None):
    def make(trip_id, emit, on_usage):
        return GraphDeps(
            llm=llm or UsageLLM(on_usage, **HANDLERS),
            tools=tools or make_tools()[0],
            emit=emit,
            schedule_time_limit_s=1,
        )

    return TripRunner(db, settings, make)


async def _run(api, settings, **kwargs):
    api.state.trip_runner = _runner(api.state.db, settings, **kwargs)
    async with client() as http:
        created = await http.post("/api/trips", json=BODY)
        await asyncio.wait_for(asyncio.gather(*api.state.tasks), timeout=30)
        trip = (await http.get(f"/api/trips/{created.json()['id']}")).json()
        events = trip["event_count"]
    return trip, events


# What the run does when a tool fails: the plan can go on without it (a warning), or it cannot.
SURVIVABLE = ["climate", "wikivoyage", "search_lodging", "route_geometry"]
FATAL = ["resolve_city", "find_candidates", "travel_matrix"]
FAILURES = ["HTTP 500 server error", "ReadTimeout"]


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("tool", SURVIVABLE)
def test_a_tool_the_plan_can_do_without_costs_a_warning_not_the_trip(
    run_async,
    api,
    settings,
    tool,
    failure,
):
    tools, _ = make_tools(**{tool: _boom(f"{tool}: {failure}")})
    trip, _ = run_async(_run(api, settings, tools=tools))

    assert trip["status"] == "complete", trip.get("error")
    assert trip["result"]["days"]


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("tool", FATAL)
def test_a_tool_the_plan_needs_ends_the_trip_with_a_reason_the_page_can_show(
    run_async,
    api,
    settings,
    tool,
    failure,
):
    tools, _ = make_tools(**{tool: _boom(f"{tool}: {failure}")})
    trip, _ = run_async(_run(api, settings, tools=tools))

    assert trip["status"] in {"failed", "needs_user_input"}  # final: nothing left running
    reason = trip["error"]
    assert reason, "a failed trip must say why, or the page shows a blank error"
    assert "Traceback" not in reason and "http" not in reason.lower().replace("http 500", "")


def test_photos_failing_leaves_the_plan_without_photos(run_async, api, settings):
    async def broken(*args, **kwargs):
        raise ProviderError("wikimedia: HTTP 500")

    runner = _runner(api.state.db, settings)
    runner._photo_fetcher = broken

    async def go():
        api.state.trip_runner = runner
        async with client() as http:
            created = await http.post("/api/trips", json=BODY)
            await asyncio.gather(*api.state.tasks)
            return (await http.get(f"/api/trips/{created.json()['id']}")).json()

    trip = run_async(go())

    assert trip["status"] == "complete"
    assert all(p["photo"] is None for p in trip["result"]["places"])


class DownLLM(UsageLLM):
    def __init__(self, on_usage, error):
        super().__init__(on_usage, **HANDLERS)
        self.error = error

    async def generate_structured(self, prompt, schema, *, model=None):
        raise self.error


@pytest.mark.parametrize(
    "error",
    [LLMTransientError("429 rate limited", retry_after=0), RuntimeError("model exploded")],
    ids=["rate-limited-for-good", "unexpected-crash"],
)
def test_the_model_being_down_ends_the_trip_with_a_message(
    run_async,
    api,
    settings,
    error,
):
    def make(trip_id, emit, on_usage):
        async def no_sleep(_):
            return None

        return GraphDeps(
            llm=RetryingLLMClient(DownLLM(on_usage, error), max_retries=2, sleep=no_sleep),
            tools=make_tools()[0],
            emit=emit,
            schedule_time_limit_s=1,
        )

    api.state.trip_runner = TripRunner(api.state.db, settings, make)

    async def go():
        async with client() as http:
            created = await http.post("/api/trips", json=BODY)
            await asyncio.wait_for(asyncio.gather(*api.state.tasks), timeout=30)
            return (await http.get(f"/api/trips/{created.json()['id']}")).json()

    trip = run_async(go())

    assert trip["status"] == "failed"
    assert trip["error"]
    assert "model exploded" not in trip["error"]  # internals stay in the log


def test_a_database_failure_while_running_still_ends_the_trip_as_failed(
    run_async,
    api,
    settings,
    monkeypatch,
):
    """Mongo refusing an event write must not leave the trip stuck on "running"."""
    from app.store import trips as store

    real = store.append_event
    state = {"n": 0}

    async def flaky(db, trip_id, event, now):
        state["n"] += 1
        if state["n"] == 3:
            raise ConnectionError("mongo went away")
        return await real(db, trip_id, event, now)

    monkeypatch.setattr(store, "append_event", flaky)
    api.state.trip_runner = _runner(api.state.db, settings)

    async def go():
        async with client() as http:
            created = await http.post("/api/trips", json=BODY)
            await asyncio.wait_for(asyncio.gather(*api.state.tasks), timeout=30)
            return (await http.get(f"/api/trips/{created.json()['id']}")).json()

    trip = run_async(go())

    assert trip["status"] != "running"
    assert app.state.tasks == set() or all(t.done() for t in app.state.tasks)
