from datetime import date, datetime

from app.graph.guards import (
    MAX_CANDIDATES_IN_PROMPT,
    accept_picks,
    candidate_view,
    hours_hint,
    resolve_must_dos,
    select_drops,
)
from app.graph.schemas import PickDraft, PickItem
from app.graph.state import ShortlistEntry
from app.graph.stay import build_stay, centroid, haversine_m
from app.models.place import HoursConfidence, HoursWindow, OpeningHours, Place
from app.planning.models import DayPlan, Severity, Stop, Violation, ViolationCode

NOW = datetime(2026, 12, 1)


def mk(n: int, name: str, hours=None, lat=26.9, lon=75.8) -> Place:
    return Place(
        id=f"geoapify:{n}",
        fetched_at=NOW,
        name=name,
        lat=lat,
        lon=lon,
        categories=["tourism.sights"],
        opening_hours=hours,
        hours_confidence=HoursConfidence.VERIFIED if hours else HoursConfidence.UNKNOWN,
    )


def test_candidate_view_caps_at_80_and_keeps_must_dos_first():
    places = [mk(i, f"Place {i}") for i in range(200)]
    by_interest = {"history": [p.id for p in places[:100]], "food": [p.id for p in places[100:]]}

    view = candidate_view(places, by_interest, first=["geoapify:199"])

    assert len(view) == MAX_CANDIDATES_IN_PROMPT
    assert view[0][0] == "p01" and view[0][1].id == "geoapify:199"
    assert view[-1][0] == "p80"
    interests = {i for _, _, ints in view for i in ints}
    assert interests == {"history", "food"}  # round-robin: neither interest crowds out the other


def test_hours_hint_says_when_hours_are_not_verified():
    open_mon = OpeningHours(windows=[HoursWindow(weekday=0, open="09:00", close="17:00")])
    assert hours_hint(mk(1, "A", open_mon)) == "verified hours, open Mon"
    assert hours_hint(mk(2, "B")) == "hours unverified"


def test_must_do_matching_is_done_in_code():
    places = [mk(1, "City Palace Jaipur"), mk(2, "Hawa Mahal")]

    matches, unmatched = resolve_must_dos(["city palace", "Eiffel Tower", "Hawa Mahall"], places)

    assert matches == {"city palace": "geoapify:1", "Hawa Mahall": "geoapify:2"}
    assert unmatched == ["Eiffel Tower"]


def test_accept_picks_clamps_values_and_dedupes():
    places = [mk(1, "A"), mk(2, "B")]
    view = candidate_view(places, {"history": [p.id for p in places]})
    draft = PickDraft(
        picks=[
            PickItem(
                id="p01", duration_min=5, priority=9, est_cost=float("nan"), reason="x " * 300
            ),
            PickItem(id="P01", duration_min=60, priority=3, reason="dup"),
            PickItem(id="p02", duration_min=9999, priority=0, est_cost=-3, reason="y"),
        ]
    )

    result = accept_picks(draft, view, [], max_total=5)

    a, b = result.entries
    assert (a.duration_min, a.priority, a.cost_source) == (20, 5, "category_default")
    assert len(a.reason) <= 200
    assert (b.duration_min, b.priority, b.est_cost) == (300, 1, 8.0)
    assert len(result.entries) == 2


def test_select_drops_never_drops_must_dos():
    def entry(pid, priority, cost, must=False):
        return ShortlistEntry(
            place_id=pid,
            name=pid,
            duration_min=60,
            priority=priority,
            est_cost=cost,
            cost_source="llm",
            reason="",
            must_do=must,
        )

    shortlist = [entry("a", 5, 40, must=True), entry("b", 1, 40), entry("c", 3, 40)]
    day = DayPlan(
        date=date(2026, 12, 7),
        hotel_id="h",
        hotel_depart="09:00",
        hotel_return="12:00",
        stops=[
            Stop(
                place_id=p,
                arrive="09:00",
                start="09:00",
                depart="10:00",
                travel_min_from_previous=0,
            )
            for p in ("a", "b", "c")
        ],
        travel_min=0,
    )
    budget_violation = Violation(
        code=ViolationCode.BUDGET, severity=Severity.ERROR, item="trip", message="over"
    )

    drops = select_drops([budget_violation], [day], shortlist, budget=80)

    assert drops == {"b"}  # lowest priority goes first; 120 -> 80 fits; "a" is a must-do


def test_stay_picks_lodging_nearest_the_centre_and_builds_dated_links():
    centre = centroid([(26.90, 75.80), (26.92, 75.82)])
    pool = [mk(1, "Far", lat=27.5, lon=76.5), mk(2, "Near", lat=26.911, lon=75.81)]

    stay = build_stay(centre, pool, "Jaipur", date(2026, 12, 7), date(2026, 12, 9), 2)

    assert stay.hotel.name == "Near" and stay.source == "lodging"
    assert [a.name for a in stay.alternatives] == ["Far"]
    booking = stay.links[0].url
    assert "checkin=2026-12-07" in booking and "checkout=2026-12-09" in booking
    assert "group_adults=2" in booking


def test_one_day_trip_still_gets_a_valid_checkout_and_empty_pool_a_fallback():
    stay = build_stay((26.9, 75.8), [], "Jaipur", date(2026, 12, 7), date(2026, 12, 7), 1)

    assert stay.source == "centre_fallback" and stay.hotel.matrix_index == 0
    assert "checkout=2026-12-08" in stay.links[0].url


def test_haversine_is_roughly_right():
    assert 110_000 < haversine_m(26.0, 75.0, 27.0, 75.0) < 112_500  # one degree of latitude


def test_must_do_cost_comes_from_the_category_table_not_the_model():
    places = [mk(1, "City Palace"), mk(2, "Hawa Mahal")]
    view = candidate_view(places, {"history": [p.id for p in places]})
    draft = PickDraft(
        picks=[
            PickItem(id="p01", duration_min=60, priority=5, est_cost=99.0, reason="must"),
            PickItem(id="p02", duration_min=60, priority=3, est_cost=7.5, reason="other"),
        ]
    )

    result = accept_picks(draft, view, ["geoapify:1"], max_total=5, travellers=3)

    palace, other = result.entries
    assert (palace.est_cost, palace.cost_source) == (24.0, "category_default")  # $8 x 3 people
    assert (other.est_cost, other.cost_source) == (7.5, "llm")  # non-must-dos keep the estimate


def test_must_do_the_model_left_out_is_costed_per_traveller():
    places = [mk(1, "City Palace")]
    view = candidate_view(places, {"history": [p.id for p in places]})

    result = accept_picks(PickDraft(picks=[]), view, ["geoapify:1"], max_total=5, travellers=2)

    assert result.forced_must_dos == ["geoapify:1"]
    assert result.entries[0].est_cost == 16.0
