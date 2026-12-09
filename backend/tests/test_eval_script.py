"""The evaluation's conversion and scoring, with hand-made data. No LLM, no network."""

import json
from datetime import UTC, date, datetime, time

from app.models.geo import TravelMatrix
from app.models.place import HoursConfidence, HoursWindow, OpeningHours, Place
from app.planning.models import Hotel
from scripts import eval as ev

DATES = [date(2027, 3, 1), date(2027, 3, 2)]  # a Monday and a Tuesday
HOTEL = Hotel(id="h", name="Hotel", matrix_index=0)


def place(pid: str, name: str, windows=None, verified=True) -> Place:
    hours = OpeningHours(windows=windows) if windows is not None else None
    return Place(
        id=pid,
        fetched_at=datetime.now(UTC),
        name=name,
        lat=0,
        lon=0,
        categories=["tourism.sights"],
        opening_hours=hours,
        hours_confidence=HoursConfidence.VERIFIED if verified else HoursConfidence.UNKNOWN,
    )


def matrix(minutes: float) -> TravelMatrix:
    n = 3  # hotel, a, b
    grid = [[0.0 if i == j else minutes for j in range(n)] for i in range(n)]
    return TravelMatrix(
        profile="driving-car", minutes=grid, distance_m=grid, fetched_at=datetime.now(UTC)
    )


PLACES = {
    "a": place(
        "a", "Fort", [HoursWindow(weekday=w, open=time(9), close=time(17)) for w in range(7)]
    ),
    # closed on Mondays (weekday 0)
    "b": place(
        "b", "Museum", [HoursWindow(weekday=w, open=time(9), close=time(17)) for w in range(1, 7)]
    ),
}
INDEX = {"a": 1, "b": 2}


def plan_from(days: list[list[ev.MappedStop]], mins: float = 15):
    mapped = ev.MappedPlan(days=[ev.MappedDay(day=i + 1, stops=s) for i, s in enumerate(days)])
    return ev.build_day_plans(mapped, DATES, HOTEL, INDEX, PLACES, matrix(mins))


def test_parse_clock():
    assert ev.parse_clock("09:30") == 570
    assert ev.parse_clock("9:30 PM") == 21 * 60 + 30
    assert ev.parse_clock("12 AM") == 0
    assert ev.parse_clock("nonsense") is None
    assert ev.parse_clock(None) is None
    assert ev.parse_clock("25:00") is None


def score(days, mins=15, budget=None, must=(), pace="balanced", travellers=1):
    plan, costs, notes = plan_from(days, mins)
    from app.planning.models import Pace, TripRequest
    from app.planning.validator import validate

    ids = {s.place_id for d in plan for s in d.stops}
    facts = ev.facts_for(ids | set(must), PLACES, INDEX, costs, travellers)
    req = TripRequest(hotel=HOTEL, pace=Pace(pace), budget=budget, must_do_ids=list(must))
    return ev.count_by_rule(validate(plan, req, facts, matrix(mins))), notes


def test_clean_plan_has_no_errors():
    rules, notes = score(
        [[ev.MappedStop(name="Fort", candidate_id="a", start="10:00", end="11:00")], []]
    )
    assert sum(rules.values()) == 0
    assert notes["missing_days"] == []


def test_unmapped_name_is_a_violation():
    rules, notes = score([[ev.MappedStop(name="Secret Cafe", start="10:00", end="11:00")], []])
    assert rules["UNKNOWN_PLACE"] == 1
    assert notes["unmapped"] == ["Secret Cafe"]


def test_closed_monday_and_too_short_transfer():
    day = [
        ev.MappedStop(name="Fort", candidate_id="a", start="09:30", end="10:30"),
        # only 5 minutes after leaving the fort, the trip takes 15; museum is closed Mondays
        ev.MappedStop(name="Museum", candidate_id="b", start="10:35", end="11:30"),
    ]
    rules, _ = score([day, []])
    assert rules["CLOSED"] == 1
    assert rules["TRANSFER"] == 1


def test_day_too_long_budget_and_missing_must_do():
    day = [
        ev.MappedStop(name="Fort", candidate_id="a", start="08:00", end="09:00", est_cost_usd=80)
    ]
    day2 = [
        ev.MappedStop(name="Museum", candidate_id="b", start="10:00", end="20:30", est_cost_usd=50)
    ]
    rules, _ = score([day, day2], budget=100, must=("a", "zzz"))
    assert rules["DAY_TOO_LONG"] == 1  # 09:45 to ~21:00 is over 10 hours
    assert rules["BUDGET"] == 1
    assert rules["MUST_DO_MISSING"] == 1  # "zzz" never scheduled


def test_missing_times_are_inferred_and_extra_days_ignored():
    plan, _, notes = plan_from(
        [[ev.MappedStop(name="Fort", candidate_id="a")], [], [ev.MappedStop(name="X")]]
    )
    assert notes["inferred_times"] == 2 and notes["extra_days"] == [3]
    assert len(plan) == 2 and plan[0].stops[0].depart > plan[0].stops[0].start


def test_summary_counts_failed_runs_as_not_clean():
    clean = {
        "ok": True,
        "rules": {r.value: 0 for r in ev.ERROR_RULES},
        "warnings": 0,
        "seconds": 10,
        "cost_usd": 0.1,
        "calls": 1,
        "tokens": 5,
    }
    failed = {**clean, "ok": False, "rules": {}}
    text = ev.summarize({"plain": [clean, failed], "grounded": [clean], "pipeline": [clean]})
    plain_row = next(line for line in text.splitlines() if line.startswith("| plain | 1/2"))
    assert "| 1 | 50% |" in plain_row


def test_score_request_reads_stored_files(tmp_path):
    spec = {
        "id": "t",
        "destination": "X",
        "start_date": "2027-03-01",
        "end_date": "2027-03-02",
        "interests": ["history"],
        "pace": "balanced",
        "budget": None,
        "travellers": 1,
        "must_do": [],
    }
    (tmp_path / "request.json").write_text(json.dumps(spec))
    (tmp_path / "context.json").write_text(
        json.dumps(
            {
                "hotel": HOTEL.model_dump(),
                "dates": ["2027-03-01", "2027-03-02"],
                "pace": "balanced",
                "must_do_ids": [],
                "matrix_places": ["a", "b"],
                "matrix": matrix(15).model_dump(mode="json"),
                "places": {
                    pid: {
                        "name": p.name,
                        "lat": 0,
                        "lon": 0,
                        "categories": p.categories,
                        "hours_raw": None,
                        "hours_confidence": "verified",
                        "opening_hours": p.opening_hours.model_dump(mode="json"),
                    }
                    for pid, p in PLACES.items()
                },
            }
        )
    )
    mapped = ev.MappedPlan(
        days=[
            ev.MappedDay(
                day=1,
                stops=[ev.MappedStop(name="Museum", candidate_id="b", start="10:00", end="11:00")],
            )
        ]
    )
    (tmp_path / "plain.json").write_text(
        json.dumps(
            {
                "mapped": mapped.model_dump(),
                "seconds": 3,
                "generation_usage": {"calls": 1, "cost_usd": 0.2, "tokens": 9},
            }
        )
    )
    scored = ev.score_request(tmp_path, "plain")
    assert scored and scored["ok"] and scored["rules"]["CLOSED"] == 1  # Monday
    (tmp_path / "pipeline.json").write_text(json.dumps({"plan": [], "seconds": 1}))
    assert ev.score_request(tmp_path, "pipeline")["ok"] is False


def test_requests_file_is_30_requests_over_5_cities():
    specs = json.loads(ev.REQUESTS_PATH.read_text(encoding="utf-8"))
    assert len(specs) == 30 and len({s["destination"] for s in specs}) == 5
    assert len({s["id"] for s in specs}) == 30
