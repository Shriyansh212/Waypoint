"""A 3-city trip, planned by the real graph with fake tools and a fake LLM."""

from datetime import date, time

import pytest

from app.graph import GraphDeps, Leg, UserRequest
from app.graph.multicity import plan_multi_city
from app.planning.models import TransferMode
from app.planning.validator import validate_transfer_days
from app.services.trip_result import build_result, merge_legs
from tests.support.graph_fakes import EIGHT, FakeLLM, brief, pick, three_city_tools, writer

START = date(2026, 12, 7)  # a Monday


def request(**kw) -> UserRequest:
    return UserRequest(
        start_date=START,
        interests=["history", "food"],
        legs=[
            Leg(city="Jaipur", nights=2),
            Leg(city="Agra", nights=2),
            Leg(city="Delhi", nights=2),
        ],
        **kw,
    )


@pytest.fixture
def outcome(run_async):
    tools, _ = three_city_tools()
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick(*EIGHT), WriterDraft=writer)
    deps = GraphDeps(llm=llm, tools=tools, schedule_time_limit_s=1)
    return run_async(plan_multi_city(deps, request()))


def test_request_dates_follow_from_the_nights():
    r = request()
    assert r.end_date == date(2026, 12, 13) and r.n_days == 7
    assert r.destination == "Jaipur → Agra → Delhi"


def test_three_cities_each_with_its_own_hotel_and_days(outcome):
    assert outcome.status == "complete", outcome.violations
    jaipur, agra, delhi = outcome.legs
    assert [len(s.plan) for s in outcome.legs] == [3, 3, 3]  # nights + 1 days each
    assert jaipur.plan[0].date == START and delhi.plan[-1].date == date(2026, 12, 13)
    assert all(s.stay and s.stay.hotel.id for s in outcome.legs)  # a stay chosen per city
    # the travel dates are shared: the last day of one city is the first of the next
    assert jaipur.plan[-1].date == agra.plan[0].date == date(2026, 12, 9)
    assert agra.plan[-1].date == delhi.plan[0].date == date(2026, 12, 11)


def test_a_long_travel_day_leaves_only_an_afternoon(outcome):
    jaipur, agra, _ = outcome.legs
    transfer = outcome.transfers[0]
    assert transfer.chosen_mode == TransferMode.ROAD
    assert (transfer.depart, transfer.arrive) == (time(9, 0), time(13, 0))

    leaving = jaipur.plan[-1]  # the morning is the journey
    assert leaving.stops == []
    arriving = agra.plan[0]  # 13:00 arrival + 1 h buffer: only the afternoon is free
    assert arriving.stops, "the afternoon should still be used"
    assert arriving.hotel_depart >= time(14, 0)
    assert all(s.start >= time(14, 0) for s in arriving.stops)
    assert arriving.lunch is None


def test_a_short_hop_gives_a_morning_then_an_evening(outcome):
    _, agra, delhi = outcome.legs
    assert (outcome.transfers[1].depart, outcome.transfers[1].arrive) == (time(13, 0), time(14, 40))
    leaving = agra.plan[-1]
    assert leaving.stops and leaving.hotel_return <= time(12, 0)  # back before the 13:00 departure
    assert all(s.depart <= time(12, 0) for s in leaving.stops)
    assert all(s.start >= time(15, 40) for s in delhi.plan[0].stops)


def test_the_independent_validator_agrees(outcome):
    plans = [s.plan for s in outcome.legs]
    assert validate_transfer_days(plans, outcome.transfers) == []
    assert outcome.violations == []
    assert all(not any(v.severity == "error" for v in s.violations) for s in outcome.legs)


def test_the_validator_catches_a_plan_that_ignores_the_window(outcome):
    plans = [list(s.plan) for s in outcome.legs]
    agra_first = plans[1][0]
    early = agra_first.model_copy(
        update={
            "hotel_depart": time(10, 0),
            "stops": [
                agra_first.stops[0].model_copy(
                    update={"start": time(10, 30), "depart": time(11, 30)}
                )
            ],
        }
    )
    plans[1][0] = early
    found = validate_transfer_days(plans, outcome.transfers)
    assert found and all(v.code.value == "TRANSFER_DAY" for v in found)


def test_merged_result_keeps_the_legs_and_the_transfers(outcome):
    results = [build_result(s) for s in outcome.legs]
    merged = merge_legs(results, outcome.transfers, outcome.violations, outcome.transfer_checks)
    assert merged.city == "Jaipur → Agra → Delhi"
    assert len(merged.legs) == 3 and len(merged.transfers) == 2
    assert [d.date for d in merged.days] == sorted(d.date for d in merged.days)
    assert merged.checks.total == sum(r.checks.total for r in results) + outcome.transfer_checks
    assert merged.estimated_cost_usd == round(sum(r.estimated_cost_usd for r in results), 2)
    # each transfer has alternatives, and only the road time is not an estimate
    modes = {o.mode: o.estimated for o in merged.transfers[0].options}
    assert modes[TransferMode.ROAD] is False and modes[TransferMode.RAIL] is True


def test_a_budget_is_split_by_nights(run_async):
    tools, _ = three_city_tools()
    llm = FakeLLM(BriefDraft=brief, PickDraft=pick(*EIGHT), WriterDraft=writer)
    deps = GraphDeps(llm=llm, tools=tools, schedule_time_limit_s=1)
    run_async(plan_multi_city(deps, request(budget=600)))
    budgets = [
        p.split("about $")[1].split(" ")[0] for p in llm.prompts("PickDraft") if "about $" in p
    ]
    assert set(budgets) == {"200"}  # 600 over three 2-night legs
