"""The planning graph end to end, with a fake LLM and fake tools. No network, no real model."""

from datetime import date

from app.graph.nodes import HAIKU, SONNET
from app.graph.schemas import PickItem, Preferences
from app.graph.state import UserRequest
from app.tools import NotFoundError, ProviderError
from tests.support.graph_fakes import (
    EIGHT,
    MONDAY,
    FakeLLM,
    brief,
    make_tools,
    pick,
    request,
    run,
    stops,
    writer,
)

# ---- the happy path -------------------------------------------------------


def test_full_run_produces_a_validated_plan_with_routes_and_copy(run_async):
    tools, calls = make_tools()
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick(*EIGHT), WriterDraft=writer)

    state = run(run_async, llm, request(), tools)

    assert state.status == "complete"
    assert state.violations == [] or all(v.severity == "warning" for v in state.violations)
    assert len(stops(state)) == 8 and state.attempts == 1
    assert all(d.route is not None for d in state.plan if d.stops)  # routes stored on DayPlan
    assert calls["route_geometry"] == len([d for d in state.plan if d.stops])
    # models: cheap one for research, strong one for picking and writing;
    # no free text, so no parse call
    assert llm.models("BriefDraft") == [HAIKU]
    assert llm.models("PickDraft") == [SONNET] and llm.models("WriterDraft") == [SONNET]
    assert "Preferences" not in [name for name, _, _ in llm.calls]
    # research ran off real retrieved sections: the invented section id was dropped
    assert state.brief and len(state.brief.highlights) == 1
    assert state.brief.highlights[0].source.url.startswith("https://en.wikivoyage.org/wiki/Jaipur")
    # stay: the lodging nearest the shortlist's centre, not the far one
    assert state.stay and state.stay.hotel.name == "Hotel Near Centre"
    assert any("booking.com" in link.url and "2026-12-07" in link.url for link in state.stay.links)
    assert state.climate is not None
    assert [e.node for e in state.progress][0] == "parse_request"


def test_picks_are_estimates_with_category_fallback(run_async):
    llm = FakeLLM(
        BriefDraft=brief, PickDraft=pick("City Palace", "Amber Fort", cost=None), WriterDraft=writer
    )

    state = run(run_async, llm, request())

    assert {e.cost_source for e in state.shortlist} == {"category_default"}
    assert all(e.est_cost == 8.0 for e in state.shortlist)  # tourism.sights default


# ---- guardrails -----------------------------------------------------------


def test_ids_that_are_not_candidates_are_rejected(run_async):
    def bad_pick(prompt):
        real = pick("City Palace", "Amber Fort")(prompt)
        real.picks += [
            PickItem(id="p99", duration_min=60, priority=5, reason="not shown"),
            PickItem(id="geoapify:424242", duration_min=60, priority=5, reason="invented"),
        ]
        return real

    llm = FakeLLM(BriefDraft=brief, PickDraft=bad_pick, WriterDraft=writer)

    state = run(run_async, llm, request())

    assert {e.name for e in state.shortlist} == {"City Palace", "Amber Fort"}
    warning = next(e for e in state.progress if "Rejected unknown ids" in e.message)
    assert "p99" in warning.message and "geoapify:424242" in warning.message


def test_writer_output_is_merged_by_id_and_cannot_change_the_plan(run_async):
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick(*EIGHT), WriterDraft=writer)

    state = run(run_async, llm, request())

    plan_days = {f"day:{d.date.isoformat()}" for d in state.plan}
    assert set(state.texts.day_intros) == plan_days  # "day:1999-01-01" was discarded
    assert set(state.texts.place_tips) <= set(stops(state))
    assert all(len(t) <= 600 for t in state.texts.place_tips.values())
    assert state.texts.packing_list == ["Sunscreen", "Water bottle"]
    # the writer's prompt forbids times; and the plan's stops are exactly the scheduled ones
    assert "Do not add, remove or reorder places" in llm.prompts("WriterDraft")[0]
    assert sorted(stops(state)) == sorted(e.place_id for e in state.shortlist)


# ---- retry loop -----------------------------------------------------------


def test_violation_sends_the_picker_back_with_the_problem_in_the_prompt(run_async):
    llm = FakeLLM(
        BriefDraft=brief,
        PickDraft=[pick(*EIGHT, cost=20.0), pick(*EIGHT, cost=5.0)],  # 160 then 40
        WriterDraft=writer,
    )

    state = run(run_async, llm, request(budget=100))

    assert state.attempts == 2 and state.status == "complete"
    first, second = llm.prompts("PickDraft")
    assert "REJECTED" not in first
    assert "REJECTED" in second and "[BUDGET]" in second and "estimates" in second
    assert "City Palace" in second  # it is told what it chose before
    # the feedback carries the numbers it needs to change the shortlist
    assert "| $20 | priority" in second  # each previous pick with its cost
    assert "You were $60 over" in second  # 8 x $20 = $160 against $100
    assert "do not lower est_cost" in second
    # every attempt and its violations are kept, so the loop can be inspected afterwards
    assert [(r.attempt, r.stage) for r in state.history] == [(1, "validate"), (2, "validate")]
    first_errors = [v.code.value for v in state.history[0].violations if v.severity == "error"]
    assert first_errors == ["BUDGET"]
    assert not any(v.severity == "error" for v in state.history[1].violations)
    assert len(state.history[0].picked) == 8 and state.history[0].picked[0].est_cost == 20.0


def test_must_do_that_alone_exceeds_the_budget_skips_the_retries(run_async):
    llm = FakeLLM(
        BriefDraft=brief, PickDraft=pick("City Palace", "Amber Fort", cost=50.0), WriterDraft=writer
    )

    state = run(run_async, llm, request(must_do=["City Palace"], budget=5))  # table cost is $8

    assert len(llm.prompts("PickDraft")) == 1  # no pointless second and third attempt
    assert state.status == "needs_user_input"
    assert any("skipping retries" in e.message for e in state.progress)
    assert any(v.code.value == "BUDGET" for v in state.violations)
    assert [e.name for e in state.shortlist] == ["City Palace"]  # must-do kept, rest dropped


def test_after_two_retries_places_are_dropped_and_the_run_continues(run_async):
    tools, calls = make_tools()
    llm = FakeLLM(
        BriefDraft=brief,
        PickDraft=pick("City Palace", "Amber Fort", "Hawa Mahal", "Jantar Mantar", cost=20.0),
        WriterDraft=writer,
    )

    state = run(run_async, llm, request(budget=30), tools)

    assert len(llm.prompts("PickDraft")) == 3  # first pick + at most 2 retries
    assert state.attempts == 3
    assert len(state.shortlist) == 1  # 4 x $20 dropped down to what fits $30
    assert not any(v.severity == "error" for v in state.violations)
    assert any("Dropped:" in e.message for e in state.progress)
    assert state.status == "complete" and calls["route_geometry"] >= 1


def test_unfixable_must_do_ends_needs_user_input_without_routes(run_async):
    tools, calls = make_tools()
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick("City Palace"), WriterDraft=writer)

    # Weekend Fort is open Sat/Sun only; the trip is Mon-Tue.
    state = run(run_async, llm, request(must_do=["Weekend Fort"]), tools)

    # closed on every trip day: no shortlist can fix that, so the picker is not asked again
    assert state.attempts == 1
    assert any(v.code.value == "MUST_DO_MISSING" for v in state.violations)
    assert state.status == "needs_user_input"
    assert calls["route_geometry"] == 0  # routes only once a plan passes
    assert state.texts is not None  # the writer still ran


def test_must_do_the_model_forgot_is_added_by_code(run_async):
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick("Hawa Mahal"), WriterDraft=writer)

    state = run(run_async, llm, request(must_do=["city palace"]))

    entry = next(e for e in state.shortlist if e.name == "City Palace")
    assert entry.must_do and entry.priority == 5
    assert any("Added must-dos" in e.message for e in state.progress)


def test_pace_caps_stops_per_day(run_async):
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick(*EIGHT), WriterDraft=writer)

    state = run(run_async, llm, request(pace="relaxed"))  # 3 per day x 2 days

    assert len(state.shortlist) == 6
    assert any("Trimmed 2" in e.message for e in state.progress)
    assert "exactly 3 stops per day" in llm.prompts("PickDraft")[0]


# ---- parse_request --------------------------------------------------------


def test_free_text_is_turned_into_preferences_by_the_cheap_model(run_async):
    llm = FakeLLM(
        Preferences=lambda p: Preferences(
            destination="Jaipur",
            interests=["history", "skydiving"],
            pace="relaxed",
            budget_usd=500,
            must_do=["Amber Fort"],
        ),
        BriefDraft=brief,
        PickDraft=pick("City Palace", "Amber Fort"),
        WriterDraft=writer,
    )
    req = UserRequest(
        start_date=MONDAY,
        end_date=date(2026, 12, 8),
        free_text="I love forts, relaxed pace, about $500, must see Amber Fort",
    )

    state = run(run_async, llm, req)

    assert llm.models("Preferences") == [HAIKU]
    assert state.request.interests == ["history"]  # "skydiving" is not a supported interest
    assert state.request.pace.value == "relaxed" and state.request.budget == 500
    assert state.request.must_do == ["Amber Fort"]
    assert "Do NOT output dates" in llm.prompts("Preferences")[0]


def test_missing_dates_stop_the_run_before_any_tool_runs(run_async):
    tools, calls = make_tools()
    llm = FakeLLM()

    state = run(run_async, llm, UserRequest(destination="Jaipur"), tools)

    assert state.status == "needs_user_input"
    assert "start_date" in state.progress[-1].message
    assert not calls and not llm.calls


def test_unknown_destination_asks_the_user(run_async):
    async def nowhere(name):
        raise NotFoundError("no result")

    tools, calls = make_tools(resolve_city=nowhere)

    state = run(run_async, FakeLLM(), request(destination="Qwertyville"), tools)

    assert state.status == "needs_user_input" and calls["find_candidates"] == 0


# ---- degradation ----------------------------------------------------------


def test_research_and_climate_failures_do_not_stop_the_trip(run_async):
    async def down(*args):
        raise ProviderError("boom")

    tools, _ = make_tools(wikivoyage=down, climate=down)
    llm = FakeLLM(PickDraft=pick(*EIGHT), WriterDraft=writer)

    state = run(run_async, llm, request(), tools)

    assert state.status == "complete" and state.brief is None and state.climate is None
    assert (
        sum(e.status == "warning" and e.node in {"research", "climate"} for e in state.progress)
        == 2
    )


def test_candidate_search_failure_fails_the_run_cleanly(run_async):
    async def down(*args):
        raise ProviderError("geoapify down")

    tools, _ = make_tools(find_candidates=down)
    llm = FakeLLM(BriefDraft=brief)

    state = run(run_async, llm, request(), tools)

    assert state.status == "failed" and llm.prompts("PickDraft") == []
    assert any(e.node == "find_places" and e.status == "error" for e in state.progress)


def test_no_lodging_falls_back_to_the_centre(run_async):
    async def none(lat, lon):
        return []

    tools, _ = make_tools(search_lodging=none)
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick(*EIGHT), WriterDraft=writer)

    state = run(run_async, llm, request(), tools)

    assert state.status == "complete" and state.stay.source == "centre_fallback"
    assert state.stay.hotel.id == "centre"


def test_failed_route_is_logged_and_reported_but_the_trip_goes_on(run_async, caplog):
    async def broken(points, profile):
        raise ProviderError("ors directions: no road within 350 m")

    tools, _ = make_tools(route_geometry=broken)
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick(*EIGHT), WriterDraft=writer)

    with caplog.at_level("WARNING", logger="waypoint.graph"):
        state = run(run_async, llm, request(), tools)

    assert state.status == "complete" and all(d.route is None for d in state.plan)
    assert "no road within 350 m" in caplog.text and "route_geometry failed" in caplog.text
    messages = [e.message for e in state.progress if e.node == "add_routes"]
    assert any(m.startswith("Routes for 0 of") for m in messages)
    assert any(m.startswith("No route for 2026-12-0") for m in messages)
