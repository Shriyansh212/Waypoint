from datetime import date, time

from app.planning.models import (
    DayPlan,
    Pace,
    Stop,
    TransferItem,
    TransferMode,
)
from app.planning.transfers import (
    build_options,
    haversine_km,
    leg_day_windows,
    links_for,
    make_transfer,
)
from app.planning.validator import count_transfer_checks, validate_transfer_days

JAIPUR, AGRA = (26.9124, 75.7873), (27.1767, 78.0081)
DELHI = (28.6139, 77.2090)
GOA = (15.4909, 73.8278)
TRAVEL_DAY = date(2027, 2, 10)


def test_haversine_jaipur_agra():
    assert 215 < haversine_km(JAIPUR, AGRA) < 235


def test_options_label_estimates_and_keep_the_measured_road_time():
    options = {
        o.mode: o
        for o in build_options("Jaipur, RJ", "Agra, UP", JAIPUR, AGRA, TRAVEL_DAY, (240.0, 235))
    }
    assert options[TransferMode.ROAD].estimated is False
    assert options[TransferMode.ROAD].minutes == 235
    assert options[TransferMode.RAIL].estimated is True
    assert TransferMode.FLIGHT not in options  # ~225 km: nobody flies


def test_no_road_option_when_the_router_failed():
    modes = {o.mode for o in build_options("Jaipur", "Agra", JAIPUR, AGRA, TRAVEL_DAY, None)}
    assert modes == {TransferMode.RAIL}


def test_flights_are_offered_only_for_long_distances():
    modes = {o.mode for o in build_options("Jaipur", "Goa", JAIPUR, GOA, TRAVEL_DAY, None)}
    assert TransferMode.FLIGHT in modes  # ~1,000 km


def test_links_have_both_cities_and_the_date_filled_in():
    flight = links_for(TransferMode.FLIGHT, "Jaipur, RJ, India", "Agra, UP", TRAVEL_DAY)
    assert "Flights%20from%20Jaipur%20to%20Agra%20on%202027-02-10" in flight[0].url
    rail = links_for(TransferMode.RAIL, "Jaipur, RJ", "Agra, UP", TRAVEL_DAY)
    assert "train+from+Jaipur+to+Agra+on+2027-02-10" in rail[0].url
    assert rail[1].url == "https://www.rome2rio.com/map/Jaipur/Agra"
    road = links_for(TransferMode.ROAD, "Jaipur", "Agra", TRAVEL_DAY)
    assert "origin=Jaipur&destination=Agra" in road[0].url


def test_a_long_transfer_leaves_at_nine_and_a_short_hop_after_a_morning():
    long = make_transfer("Jaipur", "Agra", JAIPUR, AGRA, TRAVEL_DAY, (240.0, 240))
    assert (long.depart, long.arrive) == (time(9, 0), time(13, 0))
    short = make_transfer("Agra", "Delhi", AGRA, DELHI, TRAVEL_DAY, (200.0, 100))
    assert short.chosen_mode == TransferMode.ROAD
    assert (short.depart, short.arrive) == (time(13, 0), time(14, 40))


def test_the_fastest_option_sets_the_times():
    t = make_transfer("Jaipur", "Goa", JAIPUR, GOA, TRAVEL_DAY, (1500.0, 1700))
    assert t.chosen_mode == TransferMode.FLIGHT


def test_afternoon_only_arrival_day_and_closed_departure_day():
    long = make_transfer("Jaipur", "Agra", JAIPUR, AGRA, TRAVEL_DAY, (240.0, 240))
    assert leg_day_windows(long, None, Pace.BALANCED) == {TRAVEL_DAY: (time(14, 0), time(20, 0))}
    # leaving at 09:00 leaves no usable morning: the day is closed (no length)
    assert leg_day_windows(None, long, Pace.BALANCED) == {TRAVEL_DAY: (time(9, 0), time(9, 0))}


def test_short_hop_leaves_a_morning_and_a_late_arrival_is_closed():
    short = make_transfer("Agra", "Delhi", AGRA, DELHI, TRAVEL_DAY, (200.0, 100))
    assert leg_day_windows(None, short, Pace.BALANCED)[TRAVEL_DAY] == (time(9, 0), time(12, 0))
    late = long = make_transfer("A", "B", JAIPUR, AGRA, TRAVEL_DAY, (240.0, 240))
    late = late.model_copy(update={"arrive": time(20, 0)})
    start, end = leg_day_windows(late, None, Pace.BALANCED)[TRAVEL_DAY]
    assert start == end  # arrives 20:00: nothing left of the day
    assert long.arrive == time(13, 0)


# ---- the TRANSFER_DAY rule -------------------------------------------------------------


def stop(pid: str, start: str, end: str) -> Stop:
    return Stop(
        place_id=pid,
        arrive=time.fromisoformat(start),
        start=time.fromisoformat(start),
        depart=time.fromisoformat(end),
        travel_min_from_previous=0,
    )


def day(stops: list[Stop], depart: str, back: str) -> DayPlan:
    return DayPlan(
        date=TRAVEL_DAY,
        hotel_id="h",
        hotel_depart=time.fromisoformat(depart),
        hotel_return=time.fromisoformat(back),
        stops=stops,
        travel_min=0,
    )


def transfer() -> TransferItem:
    return make_transfer("Jaipur", "Agra", JAIPUR, AGRA, TRAVEL_DAY, (240.0, 240))  # 09:00-13:00


def codes(violations):
    return [(v.code.value, v.item) for v in violations]


def test_respecting_the_window_passes():
    leaving = day([], "09:00", "09:00")
    reaching = day([stop("b1", "14:30", "16:00")], "14:00", "17:00")
    assert validate_transfer_days([[leaving], [reaching]], [transfer()]) == []
    assert count_transfer_checks([[leaving], [reaching]], [transfer()]) == 3


def test_a_visit_in_the_departure_city_that_runs_into_the_transfer_is_an_error():
    leaving = day([stop("a1", "08:00", "10:00")], "08:00", "10:30")
    reaching = day([], "13:00", "13:00")
    found = validate_transfer_days([[leaving], [reaching]], [transfer()])
    assert ("TRANSFER_DAY", "a1") in codes(found)
    assert ("TRANSFER_DAY", f"day:{TRAVEL_DAY.isoformat()}") in codes(found)  # back after 09:00


def test_a_visit_in_the_arrival_city_before_arriving_is_an_error():
    leaving = day([], "09:00", "09:00")
    reaching = day([stop("b1", "11:00", "12:00")], "10:30", "13:00")  # transfer arrives 13:00
    found = validate_transfer_days([[leaving], [reaching]], [transfer()])
    assert ("TRANSFER_DAY", "b1") in codes(found)
    assert all(v.severity.value == "error" for v in found)
    assert "11:00" in found[0].message and "13:00" in found[0].message
