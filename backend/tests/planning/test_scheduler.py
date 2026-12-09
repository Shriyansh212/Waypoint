from datetime import date, datetime, time, timedelta

import pytest

from app.models.geo import TravelMatrix
from app.models.place import HoursConfidence, HoursWindow, OpeningHours
from app.planning.models import DropReason, Hotel, LunchRule, ShortlistItem
from app.planning.scheduler import schedule

MONDAY = date(2026, 12, 7)
assert MONDAY.weekday() == 0
FAST = 1  # seconds; guided local search always uses its whole limit, so keep tests short


def days(n: int) -> list[date]:
    return [MONDAY + timedelta(days=i) for i in range(n)]


def matrix(n_points: int, minutes: int = 10) -> TravelMatrix:
    """Every pair of distinct points is `minutes` apart. Point 0 is the hotel."""
    grid = [[0.0 if i == j else float(minutes) for j in range(n_points)] for i in range(n_points)]
    return TravelMatrix(
        profile="driving-car",
        minutes=grid,
        distance_m=grid,
        fetched_at=datetime(2026, 12, 1),
    )


def hours(*windows: tuple[int, str, str]) -> OpeningHours:
    """hours((weekday, "10:00", "17:00"), ...)"""
    return OpeningHours(
        windows=[
            HoursWindow(weekday=wd, open=time.fromisoformat(o), close=time.fromisoformat(c))
            for wd, o, c in windows
        ]
    )


def item(
    n: int,
    duration: int = 60,
    priority: int = 3,
    must_do: bool = False,
    opening: OpeningHours | None = None,
    confidence: HoursConfidence | None = None,
) -> ShortlistItem:
    if confidence is None:
        confidence = HoursConfidence.VERIFIED if opening else HoursConfidence.OPEN_ACCESS_ASSUMED
    return ShortlistItem(
        place_id=f"p{n}",
        matrix_index=n,  # place n sits at matrix row n; the hotel is row 0
        duration_min=duration,
        priority=priority,
        must_do=must_do,
        opening_hours=opening,
        hours_confidence=confidence,
    )


HOTEL = Hotel(id="h1", name="Hotel", matrix_index=0)


def run(shortlist, n_days, **kwargs):
    return schedule(
        shortlist,
        days(n_days),
        HOTEL,
        matrix(len(shortlist) + 1),
        time_limit_seconds=FAST,
        **kwargs,
    )


def ids(plan) -> list[str]:
    return [s.place_id for s in plan.stops]


def minutes(t: time) -> int:
    return t.hour * 60 + t.minute


# ---- closed days -----------------------------------------------------------------------


def test_place_is_only_scheduled_on_a_day_it_is_open():
    monday_only = item(1, opening=hours((0, "09:00", "20:00")))
    tuesday_only = item(2, opening=hours((1, "09:00", "20:00")))

    plans, dropped = run([monday_only, tuesday_only], 2)

    assert dropped == []
    assert ids(plans[0]) == ["p1"]  # Monday
    assert ids(plans[1]) == ["p2"]  # Tuesday


def test_place_closed_on_every_trip_day_is_dropped_with_a_reason():
    sunday_only = item(1, must_do=True, opening=hours((6, "09:00", "20:00")))
    open_place = item(2)

    plans, dropped = run([sunday_only, open_place], 2)  # trip is Mon-Tue

    assert [(d.place_id, d.reason, d.must_do) for d in dropped] == [
        ("p1", DropReason.CLOSED_ALL_DAYS, True)
    ]
    assert sum(len(p.stops) for p in plans) == 1


def test_visit_must_fit_inside_the_opening_window():
    # Open 10:00-12:00 only, 60 min visit: must start between 10:00 and 11:00.
    short_window = item(1, duration=60, opening=hours((0, "10:00", "12:00")))

    plans, _ = run([short_window], 1)

    stop = plans[0].stops[0]
    assert time(10, 0) <= stop.start <= time(11, 0)


# ---- must-do that fits only one day ----------------------------------------------------


def test_must_do_that_fits_only_one_day_lands_on_that_day():
    # Open Wednesday 14:00-16:00 only. Other places are open daily and compete for time.
    must = item(1, duration=90, must_do=True, opening=hours((2, "14:00", "16:00")))
    fillers = [item(n, duration=120, priority=5) for n in range(2, 8)]

    plans, dropped = run([must, *fillers], 3)

    assert "p1" not in [d.place_id for d in dropped]
    assert "p1" not in ids(plans[0]) + ids(plans[1])
    wednesday = plans[2]
    assert "p1" in ids(wednesday)
    stop = next(s for s in wednesday.stops if s.place_id == "p1")
    assert time(14, 0) <= stop.start and stop.depart <= time(16, 0)


# ---- overload --------------------------------------------------------------------------


def test_overloaded_trip_drops_lowest_priority_first():
    # One day, 11h window, 45 min lunch: only three 150-min visits fit. Priorities 1..5.
    shortlist = [item(n, duration=150, priority=n) for n in range(1, 6)]

    plans, dropped = run(shortlist, 1)

    assert sorted(ids(plans[0])) == ["p3", "p4", "p5"]
    assert sorted(d.place_id for d in dropped) == ["p1", "p2"]
    assert {d.reason for d in dropped} == {DropReason.NO_ROOM}


def test_must_do_survives_overload_even_with_lowest_priority_neighbours_dropped():
    shortlist = [item(n, duration=150, priority=5) for n in range(1, 5)]
    shortlist.append(item(5, duration=150, priority=1, must_do=True))

    plans, dropped = run(shortlist, 1)

    assert "p5" in ids(plans[0])
    assert len(dropped) == 2


# ---- lunch and hours fallbacks ---------------------------------------------------------


def test_lunch_is_scheduled_inside_its_window_and_not_during_a_visit():
    shortlist = [item(n, duration=90) for n in range(1, 5)]

    plans, _ = run(shortlist, 1)

    plan = plans[0]
    assert plan.lunch is not None
    start, end = minutes(plan.lunch.start), minutes(plan.lunch.end)
    assert 12 * 60 + 30 <= start and end <= 14 * 60 + 30
    assert end - start == 45
    for stop in plan.stops:
        # a visit may not overlap the lunch
        assert minutes(stop.depart) <= start or minutes(stop.start) >= end


def test_unknown_hours_use_the_0900_1800_fallback_window():
    unknown = item(1, duration=60, confidence=HoursConfidence.UNKNOWN)

    plans, _ = run([unknown], 1)

    stop = plans[0].stops[0]
    assert time(9, 0) <= stop.start and stop.depart <= time(18, 0)


def test_unverified_hours_never_close_a_place():
    # Raw hours say closed on Monday, but they are not verified, so the fallback applies.
    shaky = item(1, opening=hours((1, "09:00", "17:00")), confidence=HoursConfidence.UNKNOWN)

    plans, dropped = run([shaky], 1)

    assert dropped == []
    assert ids(plans[0]) == ["p1"]


def test_lunch_can_be_disabled():
    plans, _ = run([item(1)], 1, lunch=None)
    assert plans[0].lunch is None


def test_day_plan_times_are_consistent():
    shortlist = [item(n, duration=45) for n in range(1, 4)]
    plans, _ = run(shortlist, 1)
    plan = plans[0]

    clock = minutes(plan.hotel_depart)
    for stop in plan.stops:
        arrive = clock + stop.travel_min_from_previous
        assert minutes(stop.arrive) == arrive
        assert minutes(stop.start) >= arrive
        assert minutes(stop.depart) == minutes(stop.start) + 45
        clock = minutes(stop.depart)
    assert minutes(plan.hotel_return) == clock + 10
    assert plan.travel_min == 10 * (len(plan.stops) + 1)
    assert time(9, 0) <= plan.hotel_depart and plan.hotel_return <= time(20, 0)


# ---- determinism and validation --------------------------------------------------------


def test_same_input_gives_same_output():
    shortlist = [
        item(1, duration=120, priority=2),
        item(
            2, duration=90, priority=4, opening=hours((0, "10:00", "16:00"), (1, "09:00", "20:00"))
        ),
        item(3, duration=60, priority=3, must_do=True, opening=hours((1, "11:00", "15:00"))),
        item(4, duration=150, priority=1),
        item(5, duration=75, priority=5),
        item(6, duration=100, priority=3),
    ]

    first = run(shortlist, 2)
    second = run(shortlist, 2)

    assert [p.model_dump() for p in first[0]] == [p.model_dump() for p in second[0]]
    assert [d.model_dump() for d in first[1]] == [d.model_dump() for d in second[1]]


def test_unroutable_leg_is_never_used():
    grid = matrix(3)
    grid.minutes[0][2] = None  # hotel -> p2 cannot be routed
    grid.minutes[2][0] = None
    grid.minutes[1][2] = None
    grid.minutes[2][1] = None

    plans, dropped = schedule([item(1), item(2)], days(1), HOTEL, grid, time_limit_seconds=FAST)

    assert ids(plans[0]) == ["p1"]
    assert [d.place_id for d in dropped] == ["p2"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"day_window": (time(20, 0), time(9, 0))}, "day_window"),
        ({"lunch": LunchRule(window_start=time(8, 0))}, "inside the day window"),
        ({"lunch": LunchRule(window_end=time(13, 0))}, "shorter than the lunch"),
    ],
)
def test_invalid_parameters_are_rejected(kwargs, message):
    with pytest.raises(ValueError, match=message):
        schedule([item(1)], days(1), HOTEL, matrix(2), time_limit_seconds=FAST, **kwargs)


def test_empty_days_is_rejected():
    with pytest.raises(ValueError, match="days"):
        schedule([item(1)], [], HOTEL, matrix(2), time_limit_seconds=FAST)


# ---- per-day stop cap and spread across days --------------------------------------------


def test_no_day_exceeds_the_stop_cap():
    # Ten-minute hops and short visits: time alone would let all six fit on one day.
    shortlist = [item(n, duration=30) for n in range(1, 7)]

    plans, dropped = run(shortlist, 2, max_stops_per_day=3)

    assert dropped == []
    assert [len(p.stops) for p in plans] == [3, 3]


def test_cap_is_hard_so_overflow_is_dropped_lowest_priority_first():
    shortlist = [item(1, priority=5), item(2, priority=4), item(3, priority=1), item(4, priority=2)]

    plans, dropped = run(shortlist, 1, max_stops_per_day=2)

    assert sorted(ids(plans[0])) == ["p1", "p2"]
    assert sorted(d.place_id for d in dropped) == ["p3", "p4"]


def test_stops_are_spread_so_no_day_is_left_empty():
    shortlist = [item(n, duration=30) for n in range(1, 7)]

    plans, dropped = run(shortlist, 3, max_stops_per_day=3)

    assert dropped == []
    # Fewer, longer days would cost less travel; the spread incentive is what prevents that.
    assert [len(p.stops) for p in plans] == [2, 2, 2]


def test_spread_never_beats_a_closed_day():
    # Both places are Tuesday-only, so Monday must stay empty rather than break opening hours.
    tuesday = hours((1, "09:00", "20:00"))
    shortlist = [item(1, opening=tuesday), item(2, opening=tuesday)]

    plans, dropped = run(shortlist, 2, max_stops_per_day=3)

    assert dropped == [] and ids(plans[0]) == [] and len(plans[1].stops) == 2


# ---- per-day windows (travel days of a multi-city trip) ----------------------------------


def test_day_window_override_keeps_stops_inside_it():
    afternoon = {MONDAY: (time(14, 0), time(20, 0))}
    plan, dropped = run([item(1), item(2), item(3)], 1, day_windows=afternoon)
    assert not dropped
    day = plan[0]
    assert day.hotel_depart >= time(14, 0)
    assert all(s.start >= time(14, 0) for s in day.stops)
    assert day.lunch is None  # the lunch window (12:00-14:00) is not inside this day


def test_a_closed_day_gets_no_stops_and_the_places_move_to_other_days():
    closed = {MONDAY: (time(9, 0), time(9, 0))}
    plan, dropped = run([item(1), item(2), item(3)], 2, day_windows=closed)
    assert plan[0].stops == []
    assert len(plan[1].stops) == 3 and not dropped


def test_a_closed_only_day_drops_the_places_instead_of_breaking_the_window():
    closed = {MONDAY: (time(9, 0), time(9, 0))}
    plan, dropped = run([item(1)], 1, day_windows=closed)
    assert plan[0].stops == []
    assert [d.place_id for d in dropped] == ["p1"]


def test_morning_window_ends_before_the_transfer():
    morning = {MONDAY: (time(9, 0), time(12, 0))}
    plan, _ = run([item(1, 60), item(2, 60)], 1, day_windows=morning)
    assert plan[0].hotel_return <= time(12, 0)


# --- per-item constraints (user edits) -------------------------------------------------


def where(plans, place_id):
    for plan in plans:
        for position, stop in enumerate(plan.stops, start=1):
            if stop.place_id == place_id:
                return plan.date, position, stop
    return None


def test_constraint_fixes_the_day():
    from app.planning.models import ItemConstraint

    shortlist = [item(i) for i in range(1, 5)]
    plans, dropped = run(
        shortlist, 3, constraints={"p1": ItemConstraint(day=days(3)[2], required=True)}
    )
    assert not dropped
    assert where(plans, "p1")[0] == days(3)[2]


def test_constraint_pins_the_start_time():
    from app.planning.models import ItemConstraint

    shortlist = [item(i) for i in range(1, 4)]
    plans, dropped = run(
        shortlist,
        1,
        constraints={"p2": ItemConstraint(start=time(15, 0), required=True)},
    )
    assert not dropped
    assert where(plans, "p2")[2].start == time(15, 0)


def test_constraint_fixes_the_position():
    from app.planning.models import ItemConstraint

    shortlist = [item(i, duration=45) for i in range(1, 5)]
    plans, dropped = run(
        shortlist,
        1,
        constraints={"p4": ItemConstraint(day=days(1)[0], position=1, required=True)},
    )
    assert not dropped
    assert where(plans, "p4")[1] == 1


def test_pin_outside_opening_hours_cannot_be_placed():
    from app.planning.models import ItemConstraint

    shortlist = [item(1, opening=hours((0, "10:00", "12:00")))]
    plans, dropped = run(
        shortlist, 1, constraints={"p1": ItemConstraint(start=time(15, 0), required=True)}
    )
    assert [d.reason for d in dropped] == [DropReason.CLOSED_ALL_DAYS]
    assert not plans[0].stops


def test_required_place_is_not_dropped_for_a_better_one():
    from app.planning.models import ItemConstraint

    # One day, room for 3 hours of visits: a low-priority required place beats a priority-5 one.
    shortlist = [item(1, duration=120, priority=1), item(2, duration=120, priority=5)]
    plans, dropped = run(
        shortlist,
        1,
        day_window=(time(9, 0), time(12, 0)),
        lunch=None,
        constraints={"p1": ItemConstraint(required=True)},
    )
    assert [d.place_id for d in dropped] == ["p2"]
