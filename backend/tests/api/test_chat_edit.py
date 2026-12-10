"""The chat assistant's modify_plan tool: it checks and proposes, the traveller applies.

The model is scripted (no network), but everything else is real: the chat endpoint, the tool
context with its refs, the trip editor (scheduler + validator) and PATCH /items. Six edit
requests: a plain move, a pin, a removal, a vague one ("make day 2 lighter"), an impossible one
with a way out (and one with none), and an add that needs find_places first.

Each test also checks the rule that matters most: asking never changes the plan.
"""

import json
import re
from datetime import UTC, datetime

import pytest

from app.chat.schemas import AgentStep
from app.chat.services import ChatServices
from app.main import app
from app.models.place import HoursConfidence, Place
from app.services.trip_editor import TripEditor
from app.services.trip_runner import TripRunner
from app.store import cache
from tests.api.test_chat_api import parse
from tests.api.test_edit_api import get, patch, stops_by_day
from tests.api.test_trips_api import client, create_and_finish, deps_factory
from tests.support.chat_fakes import TODAY
from tests.support.graph_fakes import EIGHT, brief, haversine_matrix, pick, writer

BEACH = Place(
    id="geoapify:beach1",
    fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    name="Sunset Beach",
    lat=26.93,
    lon=75.80,
    categories=["beach"],
    hours_confidence=HoursConfidence.OPEN_ACCESS_ASSUMED,
)


def step(*calls) -> AgentStep:
    return AgentStep(action="use_tools", calls=list(calls))


def answer(text: str) -> AgentStep:
    return AgentStep(action="answer", answer=text)


def modify(*ops) -> AgentStep:
    return step({"tool": "modify_plan", "operations": list(ops)})


def get_trip() -> AgentStep:
    return step({"tool": "get_trip"})


def view_of(prompt: str) -> dict:
    found = re.search(r'<tool_result name="get_trip">\n(.*?)\n</tool_result>', prompt, re.S)
    return json.loads(found.group(1))


def result_of(prompt: str, name: str) -> str | None:
    found = re.search(rf'<tool_result name="{name}"[^>]*>\n(.*?)\n</tool_result>', prompt, re.S)
    return found.group(1) if found else None


class Bot:
    """Plays script(prompt, n) -> AgentStep, like the real model would, and keeps its prompts."""

    def __init__(self, script):
        self.script, self.prompts = script, []

    async def generate_structured(self, prompt, schema, *, model=None):
        assert schema is AgentStep
        self.prompts.append(prompt)
        return self.script(prompt, len(self.prompts))


@pytest.fixture
def chat(fake_db, settings, run_async):
    """A planned two-day trip, an editor, and a chat endpoint driven by `holder["bot"]`."""
    holder = {}

    async def sections(city):
        return []

    async def forecast(*a):
        raise AssertionError("not used")

    async def find_places(city, category):
        holder.setdefault("searches", []).append((city, category))
        return holder.get("found", [])

    async def matrix(points):
        return haversine_matrix(points)

    app.state.db, app.state.settings, app.state.tasks = fake_db, settings, set()
    app.state.sse_poll_seconds = 0.01
    app.state.trip_runner = TripRunner(fake_db, settings, deps_factory())
    app.state.trip_editor = TripEditor(fake_db, time_limit_s=1, probe_limit_s=1, matrix_fn=matrix)
    app.state.chat = ChatServices(
        llm_factory=lambda: holder["bot"],
        sections=sections,
        forecast=forecast,
        today=lambda: TODAY,
        find_places=find_places,
    )
    holder["db"] = fake_db
    return holder


async def ask(trip_id: str, message: str):
    async with client() as http:
        response = await http.post(f"/api/trips/{trip_id}/chat", json={"message": message})
    assert response.status_code == 200, response.text
    return parse(response.text)


def events_named(events, name):
    return [data for event, data in events if event == name]


def spoken(events) -> str:
    return "".join(d["text"] for d in events_named(events, "delta")).strip()


def untouched(before: dict, after: dict) -> bool:
    return (
        before["result"] == after["result"]
        and after["version_count"] == 0
        and after["pins"] == before["pins"]
    )


# ---- 1. a plain move ----------------------------------------------------------------------


def test_a_clear_move_is_proposed_not_applied_then_applies_through_patch(chat, run_async):
    def script(prompt, n):
        if n == 1:
            return get_trip()
        view = view_of(prompt)
        if n == 2:
            ref = view["days"][0]["stops"][0]["ref"]
            return modify({"op": "move", "place_id": ref, "day": 2})
        assert "OK, not applied yet" in result_of(prompt, "modify_plan")
        return answer("I can move that stop to day 2. Press Apply to confirm.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        events = await ask(trip_id, "Move the first stop of day 1 to day 2")
        asked = await get(trip_id)
        proposal = events_named(events, "proposal")[0]
        applied = await patch(trip_id, *proposal["operations"])
        return before, events, asked, proposal, applied, await get(trip_id)

    before, events, asked, proposal, applied, after = run_async(go())
    mover = stops_by_day(before["result"])[0][0]
    assert [e for e, _ in events][-2:] == ["sources", "done"]
    assert spoken(events).startswith("I can move that stop to day 2")
    assert proposal["operations"] == [{"op": "move", "place_id": mover, "day": 2}]
    assert proposal["lines"][0].endswith("to day 2") and proposal["lines"][0].startswith("Move ")
    assert proposal["preview"]["checks_total"] > 0 and proposal["preview"]["errors"] == []
    assert untouched(before, asked)  # asking changed nothing
    assert applied.status_code == 200 and mover in stops_by_day(after["result"])[1]
    assert after["version_count"] == 1


# ---- 2. a pin -----------------------------------------------------------------------------


def test_a_pin_request_becomes_a_pin_proposal(chat, run_async):
    def script(prompt, n):
        if n == 1:
            return get_trip()
        if n == 2:
            ref = view_of(prompt)["days"][0]["stops"][1]["ref"]
            return modify({"op": "pin", "place_id": ref, "time": "11:30"})
        return answer("I can start it at 11:30. Press Apply to confirm.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        events = await ask(trip_id, "I want the second stop at 11:30")
        asked = await get(trip_id)
        proposal = events_named(events, "proposal")[0]
        await patch(trip_id, *proposal["operations"])
        return before, asked, proposal, await get(trip_id)

    before, asked, proposal, after = run_async(go())
    target = stops_by_day(before["result"])[0][1]
    assert proposal["operations"] == [{"op": "pin", "place_id": target, "time": "11:30:00"}]
    assert "11:30" in proposal["lines"][0]
    assert untouched(before, asked)
    assert after["pins"] == {target: "11:30"}


# ---- 3. a removal ---------------------------------------------------------------------------


def test_a_removal_is_proposed_with_its_effect_on_the_checks(chat, run_async):
    def script(prompt, n):
        if n == 1:
            return get_trip()
        if n == 2:
            ref = view_of(prompt)["days"][1]["stops"][-1]["ref"]
            return modify({"op": "remove", "place_id": ref})
        result = result_of(prompt, "modify_plan")
        assert "Checks after:" in result and "Day 2" in result
        return answer("I can drop it. Press Apply to confirm.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        events = await ask(trip_id, "Drop the last stop on day 2")
        return before, await get(trip_id), events_named(events, "proposal")

    before, asked, proposals = run_async(go())
    victim = stops_by_day(before["result"])[1][-1]
    assert proposals[0]["operations"] == [{"op": "remove", "place_id": victim}]
    assert untouched(before, asked)


# ---- 4. a vague request ---------------------------------------------------------------------


def test_a_vague_request_is_turned_into_a_concrete_change_from_the_plan(chat, run_async):
    """ "Make day 2 lighter": the model must read priorities from the plan and choose; the code
    only checks and proposes. Here the scripted model drops day 2's lowest-priority stop."""

    def script(prompt, n):
        if n == 1:
            return get_trip()
        if n == 2:
            day = view_of(prompt)["days"][1]
            optional = [s for s in day["stops"] if not s["must_do"]]
            lowest = min(optional, key=lambda s: (s["priority"], -s["n"]))
            return modify({"op": "remove", "place_id": lowest["ref"]})
        return answer("I would drop the least important stop of day 2. Press Apply to confirm.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        events = await ask(trip_id, "make day 2 lighter")
        proposal = events_named(events, "proposal")[0]
        await patch(trip_id, *proposal["operations"])
        return before, proposal, await get(trip_id)

    before, proposal, after = run_async(go())
    day2_before = stops_by_day(before["result"])[1]
    day2_after = stops_by_day(after["result"])[1]
    (op,) = proposal["operations"]
    assert op["op"] == "remove" and op["place_id"] in day2_before
    assert len(day2_after) == len(day2_before) - 1
    # the model was given what it needs to decide: priority and must-do flags per stop
    assert '"priority":' in chat["bot"].prompts[1] and '"must_do":' in chat["bot"].prompts[1]


# ---- 5. impossible --------------------------------------------------------------------------


@pytest.fixture
def full_trip(chat, fake_db, settings):
    """Relaxed pace: 3 stops a day, 6 stops over 2 days, so both days are full."""
    app.state.trip_runner = TripRunner(
        fake_db,
        settings,
        deps_factory(BriefDraft=brief, PickDraft=pick(*EIGHT[:6]), WriterDraft=writer),
    )
    return chat


def test_an_overfull_day_is_explained_and_an_alternative_is_proposed(full_trip, run_async):
    def script(prompt, n):
        if n == 1:
            return get_trip()
        if n == 2:
            ref = view_of(prompt)["days"][1]["stops"][0]["ref"]
            return modify({"op": "move", "place_id": ref, "day": 1})
        rejected = result_of(prompt, "modify_plan")
        if n == 3:
            assert rejected.startswith("REJECTED") and "no room" in rejected.lower()
            alt = json.loads(re.search(r"operation: (\{.*\})", rejected).group(1))
            ref = view_of(prompt)["days"][1]["stops"][0]["ref"]
            return modify(alt, {"op": "move", "place_id": ref, "day": 1})
        return answer("Day 1 is full. If I drop one stop there it fits. Press Apply to confirm.")

    full_trip["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish(pace="relaxed")
        before = await get(trip_id)
        events = await ask(trip_id, "Put the first stop of day 2 on day 1")
        asked = await get(trip_id)
        proposal = events_named(events, "proposal")[0]
        applied = await patch(trip_id, *proposal["operations"])
        return before, asked, proposal, applied, await get(trip_id)

    before, asked, proposal, applied, after = run_async(go())
    assert untouched(before, asked)
    # the proposal is the checked pair: the fix, then the move the traveller asked for
    assert [o["op"] for o in proposal["operations"]] == ["remove", "move"]
    assert len(proposal["lines"]) == 2
    assert applied.status_code == 200 and after["result"]["checks"]["failed"] == 0
    assert [len(d) for d in stops_by_day(after["result"])] == [3, 2]


def test_an_impossible_request_with_no_way_out_gets_an_explanation_and_no_proposal(chat, run_async):
    def script(prompt, n):
        if n == 1:
            return get_trip()
        if n == 2:
            ref = view_of(prompt)["days"][0]["stops"][0]["ref"]
            return modify({"op": "pin", "place_id": ref, "time": "03:00"})
        assert result_of(prompt, "modify_plan").startswith("REJECTED")
        return answer("That cannot work: nothing is open at 03:00. Pick a time between 9 and 18.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        events = await ask(trip_id, "start the first stop at 3 am")
        return before, await get(trip_id), events

    before, asked, events = run_async(go())
    assert events_named(events, "proposal") == []  # nothing to apply, so no button
    assert "cannot work" in spoken(events)
    assert untouched(before, asked)


# ---- 6. a request the operations cannot express ----------------------------------------------


def test_a_beach_afternoon_goes_through_find_places_then_add(chat, run_async, fake_db):
    chat["found"] = [BEACH]

    def script(prompt, n):
        if n == 1:
            return get_trip()
        if n == 2:
            return step({"tool": "find_places", "category": "beaches"})
        if n == 3:
            found = json.loads(result_of(prompt, "find_places"))
            assert found[0]["ref"] == "c1" and found[0]["name"] == "Sunset Beach"
            return modify({"op": "add", "place_id": "c1", "day": 2, "duration_min": 120})
        return answer("Sunset Beach is the closest. I can add it to day 2. Press Apply.")

    chat["bot"] = Bot(script)

    async def go():
        await cache.upsert_places(fake_db, [BEACH])
        trip_id = await create_and_finish()
        before = await get(trip_id)
        events = await ask(trip_id, "add a beach afternoon on day 2")
        asked = await get(trip_id)
        proposal = events_named(events, "proposal")[0]
        applied = await patch(trip_id, *proposal["operations"])
        return before, asked, proposal, applied, await get(trip_id)

    before, asked, proposal, applied, after = run_async(go())
    assert chat["searches"] == [("Jaipur", "beaches")]
    assert proposal["operations"] == [
        {"op": "add", "place_id": "geoapify:beach1", "day": 2, "duration_min": 120}
    ]
    assert "Sunset Beach" in proposal["lines"][0]
    assert untouched(before, asked)
    assert applied.status_code == 200
    assert "geoapify:beach1" in stops_by_day(after["result"])[1]
    assert any(p["id"] == "geoapify:beach1" for p in after["result"]["places"])
    assert after["result"]["checks"]["failed"] == 0
    stop = next(
        s for d in after["result"]["days"] for s in d["stops"] if s["place_id"] == "geoapify:beach1"
    )
    # 120 minutes at the beach: the visit really takes that long
    start, depart = (int(x[:2]) * 60 + int(x[3:5]) for x in (stop["start"], stop["depart"]))
    assert depart - start == 120


def test_no_search_results_means_no_proposal(chat, run_async):
    chat["found"] = []

    def script(prompt, n):
        if n == 1:
            return step({"tool": "find_places", "category": "beaches"})
        assert "No new places found" in result_of(prompt, "find_places")
        return answer("I found no beaches near your trip, so I cannot add one.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        return await ask(trip_id, "add a beach afternoon")

    events = run_async(go())
    assert events_named(events, "proposal") == [] and "no beaches" in spoken(events)


# ---- guard rails ----


def test_the_model_cannot_name_a_place_it_was_not_shown(chat, run_async):
    def script(prompt, n):
        if n == 1:
            return modify({"op": "remove", "place_id": "geoapify:made-up"})
        assert "unknown place" in result_of(prompt, "modify_plan")
        return answer("I could not find that place in your plan.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        before = await get(trip_id)
        events = await ask(trip_id, "remove the thing")
        return before, await get(trip_id), events

    before, asked, events = run_async(go())
    assert events_named(events, "proposal") == [] and untouched(before, asked)


def test_a_later_failed_check_withdraws_an_earlier_good_proposal(chat, run_async):
    def script(prompt, n):
        if n == 1:
            return get_trip()
        view = view_of(prompt)
        stop = view["days"][0]["stops"][0]["ref"]
        if n == 2:
            return modify({"op": "move", "place_id": stop, "day": 2})
        if n == 3:
            return modify({"op": "move", "place_id": stop, "day": 9})  # not a day of this trip
        return answer("Day 9 is not part of your trip.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        return await ask(trip_id, "move it to day 2, no, day 9")

    assert events_named(run_async(go()), "proposal") == []


def test_without_editing_support_the_assistant_says_so(chat, run_async):
    def script(prompt, n):
        if n == 1:
            return get_trip()
        if n == 2:
            ref = view_of(prompt)["days"][0]["stops"][0]["ref"]
            return modify({"op": "remove", "place_id": ref})
        assert "NOT POSSIBLE" in result_of(prompt, "modify_plan")
        return answer("This trip cannot be edited; plan it again to change it.")

    chat["bot"] = Bot(script)

    async def go():
        trip_id = await create_and_finish()
        chat["db"]["trips"].docs[trip_id].pop("plan_data")  # planned before editing existed
        return await ask(trip_id, "remove the first stop")

    events = run_async(go())
    assert events_named(events, "proposal") == [] and "cannot be edited" in spoken(events)
