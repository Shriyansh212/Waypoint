import ast
from datetime import date, datetime, time
from pathlib import Path

from app.models.geo import TravelMatrix
from app.models.place import HoursConfidence, HoursWindow, OpeningHours
from app.planning import validator
from app.planning.models import (
    DayPlan,
    Hotel,
    Pace,
    PlaceFacts,
    Severity,
    Stop,
    TripRequest,
    ViolationCode,
)
from app.planning.validator import has_errors, validate

MONDAY = date(2026, 12, 7)
HOTEL = Hotel(id="h", name="Hotel", matrix_index=0)


def t(s: str) -> time:
    return time.fromisoformat(s)


def matrix(minutes: float | None = 10) -> TravelMatrix:
    """Points: 0 hotel, 1 = place a, 2 = place b. Every distinct pair is `minutes` apart."""
    grid = [[0.0 if i == j else minutes for j in range(3)] for i in range(3)]
    return TravelMatrix(
        profile="driving-car", minutes=grid, distance_m=grid, fetched_at=datetime(2026, 12, 1)
    )


def hours(weekday: int, open_: str, close: str, overnight: bool = False) -> OpeningHours:
    return OpeningHours(
        windows=[
            HoursWindow(weekday=weekday, open=t(open_), close=t(close), close_next_day=overnight)
        ]
    )


def place(pid: str, index: int, opening=None, cost=None) -> PlaceFacts:
    return PlaceFacts(
        id=pid,
        name=pid.upper(),
        matrix_index=index,
        opening_hours=opening,
        hours_confidence=HoursConfidence.VERIFIED if opening else HoursConfidence.UNKNOWN,
        estimated_cost=cost,
    )


def stop(pid: str, start: str, depart: str) -> Stop:
    # arrive/travel fields are the plan's own claims; the validator relies on the matrix.
    return Stop(
        place_id=pid, arrive=t(start), start=t(start), depart=t(depart), travel_min_from_previous=0
    )


def day(stops, depart="09:00", back="17:00", on=MONDAY) -> DayPlan:
    return DayPlan(
        date=on,
        hotel_id="h",
        hotel_depart=t(depart),
        hotel_return=t(back),
        stops=stops,
        travel_min=0,
    )


def request(**kw) -> TripRequest:
    return TripRequest(hotel=HOTEL, **kw)


A = place("a", 1, hours(0, "09:00", "18:00"), cost=20)
B = place("b", 2, hours(0, "09:00", "18:00"), cost=30)
PLACES = {"a": A, "b": B}


def good_plan() -> list[DayPlan]:
    # hotel 09:00 -> a 09:10-10:10 -> b 10:20-11:20 -> hotel 11:30
    return [day([stop("a", "09:10", "10:10"), stop("b", "10:20", "11:20")], back="11:30")]


def codes(violations) -> list[ViolationCode]:
    return [v.code for v in violations]


def test_a_good_plan_passes_everything():
    assert validate(good_plan(), request(budget=100, must_do_ids=["a"]), PLACES, matrix()) == []


# ---- CLOSED ----------------------------------------------------------------------------


def test_closed_when_visit_is_on_a_closed_weekday():
    places = {"a": place("a", 1, hours(1, "09:00", "18:00")), "b": B}  # a is open Tuesday only

    found = validate(good_plan(), request(), places, matrix())

    assert codes(found) == [ViolationCode.CLOSED]
    assert found[0].item == "a" and found[0].severity == Severity.ERROR
    assert "closed all day" in found[0].message


def test_closed_when_visit_runs_past_closing():
    places = {"a": place("a", 1, hours(0, "09:00", "10:00")), "b": B}  # closes before 10:10

    found = validate(good_plan(), request(), places, matrix())

    assert codes(found) == [ViolationCode.CLOSED]
    assert "09:00-10:00" in found[0].message


def test_overnight_window_keeps_a_place_open_after_midnight_rollover():
    # Sunday 20:00 -> Monday 02:00; a Monday 01:00-02:00 visit is inside it.
    nightclub = place("a", 1, hours(6, "20:00", "02:00", overnight=True))
    plan = [day([stop("a", "01:10", "01:50")], depart="01:00", back="02:00")]

    assert validate(plan, request(), {"a": nightclub}, matrix()) == []


def test_unverified_hours_never_produce_closed():
    unknown = place("a", 1)  # no hours at all

    found = validate(good_plan(), request(), {"a": unknown, "b": B}, matrix())

    assert ViolationCode.CLOSED not in codes(found)


# ---- TRANSFER --------------------------------------------------------------------------


def test_transfer_gap_shorter_than_travel_time():
    plan = [day([stop("a", "09:10", "10:10"), stop("b", "10:15", "11:15")], back="11:30")]

    found = validate(plan, request(), PLACES, matrix(10))

    assert codes(found) == [ViolationCode.TRANSFER]
    assert found[0].item == "b"
    assert "5 min" in found[0].message and "10 min" in found[0].message


def test_transfer_checks_the_hotel_legs_too():
    leaves_too_early = [day([stop("a", "09:05", "10:05")], back="10:30")]
    returns_too_soon = [day([stop("a", "09:10", "10:10")], back="10:15")]

    assert codes(validate(leaves_too_early, request(), PLACES, matrix(10))) == [
        ViolationCode.TRANSFER
    ]
    assert codes(validate(returns_too_soon, request(), PLACES, matrix(10))) == [
        ViolationCode.TRANSFER
    ]


def test_transfer_exactly_equal_to_travel_time_is_fine():
    plan = [day([stop("a", "09:10", "10:10"), stop("b", "10:20", "11:20")], back="11:30")]
    assert validate(plan, request(), PLACES, matrix(10)) == []


def test_transfer_with_no_known_route():
    found = validate(good_plan(), request(), PLACES, matrix(None))

    assert ViolationCode.TRANSFER in codes(found)
    assert "No route" in found[0].message


# ---- DAY_TOO_LONG ----------------------------------------------------------------------


def test_day_too_long_depends_on_pace():
    plan = [day([stop("a", "09:10", "10:10")], depart="09:00", back="19:30")]  # 10h30m

    relaxed = validate(plan, request(pace=Pace.RELAXED), PLACES, matrix())
    moderate = validate(plan, request(pace=Pace.BALANCED), PLACES, matrix())
    packed = validate(plan, request(pace=Pace.PACKED), PLACES, matrix())

    assert ViolationCode.DAY_TOO_LONG in codes(relaxed)
    assert ViolationCode.DAY_TOO_LONG in codes(moderate)
    assert ViolationCode.DAY_TOO_LONG not in codes(packed)
    too_long = next(v for v in moderate if v.code == ViolationCode.DAY_TOO_LONG)
    assert too_long.item == "day:2026-12-07" and "10h" in too_long.message


# ---- BUDGET ----------------------------------------------------------------------------


def test_budget_exceeded_is_labelled_as_an_estimate():
    found = validate(good_plan(), request(budget=40), PLACES, matrix())  # 20 + 30 = 50

    assert codes(found) == [ViolationCode.BUDGET]
    assert "Estimated" in found[0].message and "estimates" in found[0].message
    assert found[0].item == "trip"


def test_no_budget_means_no_budget_check():
    assert validate(good_plan(), request(budget=None), PLACES, matrix()) == []


# ---- MUST_DO_MISSING -------------------------------------------------------------------


def test_must_do_missing():
    found = validate(good_plan(), request(must_do_ids=["a", "c"]), PLACES, matrix())

    assert codes(found) == [ViolationCode.MUST_DO_MISSING]
    assert found[0].item == "c"


# ---- UNVERIFIED_HOURS ------------------------------------------------------------------


def test_unverified_hours_is_a_warning_not_a_failure():
    unknown = place("a", 1)  # hours unknown

    found = validate(good_plan(), request(), {"a": unknown, "b": B}, matrix())

    assert codes(found) == [ViolationCode.UNVERIFIED_HOURS]
    assert found[0].severity == Severity.WARNING and found[0].item == "a"
    assert not has_errors(found)


def test_unverified_warning_is_reported_once_per_place():
    unknown = place("a", 1)
    plan = [
        day([stop("a", "09:10", "10:10")], back="10:20"),
        day([stop("a", "09:10", "10:10")], back="10:20", on=date(2026, 12, 8)),
    ]

    found = validate(plan, request(), {"a": unknown}, matrix())

    assert codes(found) == [ViolationCode.UNVERIFIED_HOURS]


# ---- other behaviour -------------------------------------------------------------------


def test_unknown_place_is_an_error_not_a_crash():
    plan = [day([stop("ghost", "09:10", "10:10")], back="10:20")]

    found = validate(plan, request(), PLACES, matrix())

    assert codes(found) == [ViolationCode.UNKNOWN_PLACE]
    assert found[0].item == "ghost" and has_errors(found)


def test_every_violation_names_an_item_and_a_message():
    places = {"a": place("a", 1, hours(1, "09:00", "18:00")), "b": B}
    plan = [day([stop("a", "09:10", "10:10"), stop("b", "10:12", "11:00")], back="23:00")]

    found = validate(plan, request(budget=1, must_do_ids=["zzz"]), places, matrix())

    assert {
        ViolationCode.CLOSED,
        ViolationCode.TRANSFER,
        ViolationCode.DAY_TOO_LONG,
        ViolationCode.BUDGET,
        ViolationCode.MUST_DO_MISSING,
    } <= set(codes(found))
    assert all(v.item and v.message for v in found)


def test_validator_does_not_import_the_scheduler():
    # It has to judge plans from any source (including plain-LLM plans), so it must not
    # depend on how the scheduler builds them.
    tree = ast.parse(Path(validator.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert not any("scheduler" in m or "ortools" in m for m in imported)


def test_count_checks_counts_each_rule_applied_to_each_item():
    from app.planning.validator import count_checks

    # 2 stops: 2 hours checks + 2 transfers; 1 return leg; 1 day length; budget; 1 must-do
    assert count_checks(good_plan(), request(budget=100, must_do_ids=["a"])) == 8
    assert count_checks(good_plan(), request()) == 6  # no budget, no must-do
    assert count_checks([day([])], request()) == 1  # an empty day only has its length
