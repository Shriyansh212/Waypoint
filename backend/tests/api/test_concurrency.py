"""Phase 11a: five trips planned at the same moment. Runs must not mix state, event and usage
writes must not collide or reorder, and a model that rate-limits some calls must only slow a trip
down, not break it."""

import asyncio
from collections import Counter
from datetime import date, timedelta

from app.graph import GraphDeps
from app.planner.llm import LLMTransientError, RetryingLLMClient
from app.services.trip_runner import TripRunner
from tests.api import test_failures as base
from tests.api.test_trips_api import BODY, UsageLLM, client
from tests.support.graph_fakes import make_tools

api = base.api
N = 5
START = date(2026, 12, 7)


def _bodies():
    """Five different requests: their dates and party sizes tell the results apart."""
    return [
        {
            **BODY,
            "start_date": (START + timedelta(days=7 * i)).isoformat(),
            "end_date": (START + timedelta(days=7 * i + 1)).isoformat(),
            "travellers": i + 1,
            "interests": ["history", "food"][: 1 + i % 2],
        }
        for i in range(N)
    ]


class RateLimitedLLM(UsageLLM):
    """Refuses its first `refusals` calls with a 429, like a model that is over its limit."""

    def __init__(self, on_usage, refusals):
        super().__init__(on_usage, **base.HANDLERS)
        self.refusals = refusals
        self.refused = 0

    async def generate_structured(self, prompt, schema, *, model=None):
        await asyncio.sleep(0)  # let the other trips run in between
        if self.refused < self.refusals:
            self.refused += 1
            raise LLMTransientError("429 rate limited", retry_after=0)
        return await super().generate_structured(prompt, schema, model=model)


def _runner(db, settings, refusals_for):
    created: list[RateLimitedLLM] = []

    async def no_sleep(_):
        await asyncio.sleep(0)

    def make(trip_id, emit, on_usage):
        llm = RateLimitedLLM(on_usage, refusals_for(len(created)))
        created.append(llm)
        return GraphDeps(
            llm=RetryingLLMClient(llm, max_retries=4, sleep=no_sleep),
            tools=make_tools()[0],
            emit=emit,
            schedule_time_limit_s=1,
        )

    return TripRunner(db, settings, make), created


async def _plan_all(api, settings, refusals_for):
    api.state.trip_runner, llms = _runner(api.state.db, settings, refusals_for)
    bodies = _bodies()
    async with client() as http:
        posts = await asyncio.gather(*(http.post("/api/trips", json=b) for b in bodies))
        assert [p.status_code for p in posts] == [202] * N, [p.text for p in posts]
        await asyncio.wait_for(asyncio.gather(*api.state.tasks), timeout=60)
        ids = [p.json()["id"] for p in posts]
        trips = [(await http.get(f"/api/trips/{i}")).json() for i in ids]
    docs = [await api.state.db["trips"].find_one({"_id": i}) for i in ids]
    return bodies, ids, trips, docs, llms


def test_five_simultaneous_trips_each_keep_their_own_request_result_events_and_usage(
    run_async, api, settings
):
    bodies, ids, trips, docs, llms = run_async(_plan_all(api, settings, lambda i: 0))

    assert len(set(ids)) == N
    for body, trip, doc in zip(bodies, trips, docs, strict=True):
        assert trip["status"] == "complete", trip.get("error")
        # the request that was sent is the request that was planned
        assert trip["request"]["travellers"] == body["travellers"]
        assert trip["request"]["start_date"] == body["start_date"]
        # and the plan is for those dates, not another trip's
        days = [d["date"] for d in trip["result"]["days"]]
        assert days == [body["start_date"], body["end_date"]]
        # usage rows belong to this trip: one run's worth, never five runs' worth
        assert len(doc["usage"]) == 3
        assert Counter(u["node"] for u in doc["usage"]) == {
            "research": 1,
            "pick_places": 1,
            "write": 1,
        }
        # events: one unbroken 1..n sequence, written in order, ending in the final one
        seqs = [e["seq"] for e in doc["events"]]
        assert seqs == list(range(1, len(seqs) + 1))
        assert doc["events"][-1]["node"] == "trip" and doc["events"][-1]["phase"] == "done"
    # five runs, five separate model clients
    assert len({id(llm) for llm in llms}) == N


def test_a_model_that_rate_limits_some_calls_only_slows_those_trips_down(run_async, api, settings):
    # trips 0 and 3 are refused twice before each call succeeds; the others are never refused
    bodies, ids, trips, docs, llms = run_async(
        _plan_all(api, settings, lambda i: 2 if i in (0, 3) else 0)
    )

    assert [t["status"] for t in trips] == ["complete"] * N
    assert sum(llm.refused for llm in llms) == 4  # the refusals happened and were absorbed
    for doc in docs:
        assert len(doc["usage"]) == 3  # a refused call is retried, not billed as an extra call
    # nobody else's result changed because of the retries
    for body, trip in zip(bodies, trips, strict=True):
        assert [d["date"] for d in trip["result"]["days"]] == [body["start_date"], body["end_date"]]


def test_trips_that_cannot_get_a_model_answer_fail_alone(run_async, api, settings):
    """Two trips are refused for good (more refusals than retries); the other three finish."""
    bodies, ids, trips, docs, llms = run_async(
        _plan_all(api, settings, lambda i: 99 if i in (1, 4) else 0)
    )

    statuses = [t["status"] for t in trips]
    assert Counter(statuses) == {"complete": 3, "failed": 2}
    for trip in trips:
        if trip["status"] == "failed":
            assert "busy" in trip["error"].lower()  # the page can tell the traveller why
    assert not [t for t in api.state.tasks if not t.done()]  # nothing left running


def test_events_of_one_trip_never_appear_in_another(run_async, api, settings):
    bodies, ids, trips, docs, _ = run_async(_plan_all(api, settings, lambda i: 0))

    for doc, body in zip(docs, bodies, strict=True):
        text = " ".join(e["message"] for e in doc["events"])
        for other in bodies:
            if other is not body:
                # every message names its own city, and the final one counts its own calls
                assert other["start_date"] not in text
    finals = [d["events"][-1]["message"] for d in docs]
    assert all("3 Claude calls" in m for m in finals)
