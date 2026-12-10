"""Weather-aware swaps. The forecast is a fixture and the model is scripted: no test depends on
real weather. Everything else is real: the editor (scheduler + validator), PATCH /items, the
weather endpoints and the store."""

from datetime import UTC, date, datetime

import pytest

from app.main import app
from app.models.climate import DayForecast, Forecast
from app.models.place import HoursConfidence, Place
from app.services.trip_editor import TripEditor
from app.services.trip_runner import TripRunner
from app.services.weather import (
    VenueDraft,
    WeatherWatcher,
    rain_at,
    tag_from_categories,
)
from app.store import cache
from tests.api.test_edit_api import get, patch, stops_by_day
from tests.api.test_trips_api import client, create_and_finish, deps_factory
from tests.support.graph_fakes import NOW, haversine_matrix

TODAY = date(2026, 12, 1)  # the fixture trip starts on the 7th: inside the 16-day window
DAY1, DAY2 = "2026-12-07", "2026-12-08"
PARK, MUSEUM, CAFE = ["leisure.park"], ["entertainment.museum"], ["catering.cafe"]


def hourly(wet: dict[range, int] | None = None, base: int = 5) -> list[int]:
    values = [base] * 24
    for hours, pct in (wet or {}).items():
        for h in hours:
            values[h] = pct
    return values


def forecast_of(day1=None, day2=None) -> Forecast:
    """Rain chance per hour for the two trip days, by hand."""

    def day(d, values):
        return DayForecast(
            date=d,
            max_c=24,
            min_c=12,
            rain_mm=0,
            rain_chance_pct=max(values),
            hourly_rain_pct=values,
        )

    return Forecast(
        lat=26.9,
        lon=75.8,
        days=[day(DAY1, day1 or hourly()), day(DAY2, day2 or hourly())],
        fetched_at=NOW,
    )


MORNING_RAIN = hourly({range(9, 14): 80})  # day 1's four stops run about 09:00 to 13:00


class Venues:
    """A scripted model for the places whose categories say nothing."""

    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    async def generate_structured(self, prompt, schema, *, model=None):
        assert schema is VenueDraft
        self.prompts.append(prompt)
        return self.answer(prompt)


MUSEUM_PLACE = Place(
    id="geoapify:museum1",
    fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    name="City Museum",
    lat=26.92,
    lon=75.79,
    categories=["entertainment.museum"],
    hours_confidence=HoursConfidence.OPEN_ACCESS_ASSUMED,
)


@pytest.fixture
def rig(fake_db, settings, run_async):
    """A trip planner, an editor and a watcher whose forecast is `rig["forecast"]`."""
    rig = {"forecast": forecast_of(), "calls": [], "today": TODAY, "found": [], "venues": None}

    async def forecast(lat, lon, start, end):
        rig["calls"].append((start, end))
        if isinstance(rig["forecast"], Exception):
            raise rig["forecast"]
        return rig["forecast"]

    async def find_places(city, category):
        rig.setdefault("searches", []).append((city, category))
        return rig["found"]

    async def matrix(points):
        return haversine_matrix(points)

    app.state.db, app.state.settings, app.state.tasks = fake_db, settings, set()
    app.state.sse_poll_seconds = 0.01
    app.state.trip_runner = TripRunner(fake_db, settings, deps_factory())
    editor = TripEditor(fake_db, time_limit_s=1, probe_limit_s=1, matrix_fn=matrix)
    app.state.trip_editor = editor
    app.state.weather = rig["watcher"] = WeatherWatcher(
        fake_db,
        editor,
        forecast,
        find_places=find_places,
        llm_factory=lambda: rig["venues"],
        today=lambda: rig["today"],
        threshold=60,
    )
    rig["db"] = fake_db
    return rig


def retag(rig, trip_id, categories: dict[str, list[str]], default=CAFE):
    """Give each place of the trip its categories (the planner's fake places have one each)."""
    for place in rig["db"]["trips"].docs[trip_id]["result"]["places"]:
        place["categories"] = categories.get(place["id"], default)


async def planned(rig, outdoor_first=True, day2=CAFE):
    """A two-day trip. Day 1's first stop is a park; every other stop is indoor (`day2` lets a
    test change day 2). Returns (trip_id, day-1 park id, stops by day)."""
    trip_id = await create_and_finish()
    days = stops_by_day((await get(trip_id))["result"])
    park = days[0][0]
    cats = {park: PARK if outdoor_first else CAFE}
    cats.update({pid: day2 for pid in days[1]})
    retag(rig, trip_id, cats)
    return trip_id, park, days


async def check(rig, trip_id, **kw):
    return await rig["watcher"].check(trip_id, **kw)


# ---- tagging ----


@pytest.mark.parametrize(
    ("categories", "tag"),
    [
        (["leisure.park"], "outdoor"),
        (["natural", "leisure.park"], "outdoor"),
        (["tourism.attraction.viewpoint"], "outdoor"),  # more specific than tourism.attraction
        (["entertainment.museum"], "indoor"),
        (["catering.restaurant", "catering.cafe"], "indoor"),
        (["tourism", "tourism.sights", "tourism.sights.fort", "building.historic"], "mixed"),
        (["religion.place_of_worship"], "mixed"),
        (["leisure.park", "catering.cafe"], "mixed"),  # a cafe in a park: both
        (["tourism"], None),  # says nothing
        ([], None),
    ],
)
def test_tags_come_from_categories(categories, tag):
    assert tag_from_categories(categories) == tag


def test_rain_is_judged_over_the_visit_not_the_day():
    day = forecast_of(hourly({range(15, 18): 90})).days[0]
    from datetime import time

    assert rain_at(day, time(9, 0), time(13, 0)) == 5  # dry morning
    assert rain_at(day, time(14, 30), time(15, 30)) == 90  # the visit touches the 15:00 hour
    assert rain_at(day, time(13, 0), time(15, 0)) == 5  # ends at 15:00 sharp: that hour is not used
    no_hourly = day.model_copy(update={"hourly_rain_pct": [], "rain_chance_pct": 70})
    assert rain_at(no_hourly, time(9, 0), time(10, 0)) == 70  # falls back to the day's chance
    assert rain_at(None, time(9, 0), time(10, 0)) is None


def test_the_model_fills_only_the_gaps_and_its_tags_are_marked_inferred(rig, run_async):
    rig["forecast"] = forecast_of(MORNING_RAIN)

    async def go():
        trip_id = await create_and_finish()
        days = stops_by_day((await get(trip_id))["result"])
        mystery = days[0][0]
        retag(rig, trip_id, {mystery: []})  # no categories: only this one needs the model
        rig["venues"] = Venues(lambda prompt: VenueDraft(tags=[{"id": "a1", "tag": "outdoor"}]))
        first = await check(rig, trip_id)
        second = await check(rig, trip_id, force=True)
        return mystery, first, second

    mystery, first, second = run_async(go())
    (prompt,) = rig["venues"].prompts  # one call, one place; the other seven were not sent
    assert "a1 |" in prompt and "a2 |" not in prompt
    assert first.tags[mystery].tag == "outdoor" and first.tags[mystery].source == "inferred"
    assert all(t.source == "categories" for pid, t in first.tags.items() if pid != mystery)
    # inferred tags are remembered: the model is not asked again
    assert len(rig["venues"].prompts) == 1 and second.tags[mystery].source == "inferred"
    # and they count: an inferred-outdoor stop in the rain is a problem to solve
    assert [w.place_id for w in first.wet] == [mystery]


# ---- the check ----


def test_rain_over_the_threshold_during_an_outdoor_stop_proposes_a_swap_and_changes_nothing(
    rig, run_async
):
    rig["forecast"] = forecast_of(MORNING_RAIN)

    async def go():
        trip_id, park, days = await planned(rig)
        before = await get(trip_id)
        state = await check(rig, trip_id)
        after = await get(trip_id)
        return trip_id, park, days, before, state, after

    trip_id, park, days, before, state, after = run_async(go())
    assert state.status == "proposal" and state.threshold == 60
    (wet,) = state.wet
    assert (wet.place_id, wet.day, wet.rain_pct) == (park, 1, 80)
    proposal = state.proposal
    ops = [o.model_dump(mode="json") for o in proposal.operations]
    # the park goes to the dry day, an indoor stop of that day comes to day 1
    assert ops[0] == {"op": "move", "place_id": park, "day": 2, "position": None}
    assert ops[1]["op"] == "move" and ops[1]["place_id"] in days[1] and ops[1]["day"] == 1
    assert proposal.still_wet == 0 and proposal.checks_passed == proposal.checks_total
    assert len(proposal.lines) == 2 and proposal.lines[0].startswith("Move ")
    # nothing was applied
    assert after["result"] == before["result"] and after["version_count"] == 0
    # and the page can read it
    assert after["weather"]["status"] == "proposal"


def test_accepting_a_swap_goes_through_patch_and_the_next_check_is_clear(rig, run_async):
    rig["forecast"] = forecast_of(MORNING_RAIN)

    async def go():
        trip_id, park, days = await planned(rig)
        state = await check(rig, trip_id)
        ops = [o.model_dump(mode="json", exclude_none=True) for o in state.proposal.operations]
        applied = await patch(trip_id, *ops)
        stale = (await get(trip_id))["weather"]
        recheck = await check(rig, trip_id, force=True)
        return park, applied, stale, recheck, await get(trip_id)

    park, applied, stale, recheck, after = run_async(go())
    assert applied.status_code == 200 and park in stops_by_day(after["result"])[1]
    assert stale["status"] == "stale" and stale["proposal"] is None  # the plan moved on
    assert recheck.status == "clear" and recheck.proposal is None


@pytest.mark.parametrize(("chance", "status"), [(59, "clear"), (60, "proposal"), (100, "proposal")])
def test_the_threshold_is_inclusive(rig, run_async, chance, status):
    rig["forecast"] = forecast_of(hourly({range(9, 14): chance}))

    async def go():
        trip_id, *_ = await planned(rig)
        return await check(rig, trip_id)

    assert run_async(go()).status == status


def test_rain_when_no_outdoor_stop_is_visited_is_not_a_problem(rig, run_async):
    rig["forecast"] = forecast_of(hourly({range(14, 20): 95}))  # day 1's stops end by 13:00

    async def go():
        trip_id, *_ = await planned(rig)
        return await check(rig, trip_id)

    assert run_async(go()).status == "clear"


def test_mixed_places_are_not_swapped(rig, run_async):
    rig["forecast"] = forecast_of(MORNING_RAIN)

    async def go():
        trip_id, park, _ = await planned(rig)
        retag(rig, trip_id, {park: ["tourism.sights", "building.historic"]})  # a fort: mixed
        return await check(rig, trip_id)

    assert run_async(go()).status == "clear"


def test_with_no_indoor_stop_on_a_dry_day_a_new_indoor_place_replaces_it(rig, run_async, fake_db):
    rig["forecast"] = forecast_of(MORNING_RAIN)
    rig["found"] = [MUSEUM_PLACE]

    async def go():
        await cache.upsert_places(fake_db, [MUSEUM_PLACE])
        trip_id, park, days = await planned(rig, day2=PARK)  # day 2 is all outdoor
        before = await get(trip_id)
        state = await check(rig, trip_id)
        ops = [o.model_dump(mode="json", exclude_none=True) for o in state.proposal.operations]
        applied = await patch(trip_id, *ops)
        return park, before, state, ops, applied, await get(trip_id)

    park, before, state, ops, applied, after = run_async(go())
    assert state.status == "proposal"
    assert ops == [
        {"op": "remove", "place_id": park},
        {"op": "add", "place_id": "geoapify:museum1", "day": 1, "duration_min": 60},
    ]
    assert "City Museum" in state.proposal.lines[1]
    assert {c for _, c in rig["searches"]} == {"museums", "art"}
    assert applied.status_code == 200
    assert "geoapify:museum1" in stops_by_day(after["result"])[0]
    assert park not in sum(stops_by_day(after["result"]), [])


def test_when_nothing_fits_the_traveller_is_told_and_nothing_is_proposed(rig, run_async):
    rig["forecast"] = forecast_of(MORNING_RAIN, MORNING_RAIN)  # both days wet, no candidates

    async def go():
        trip_id, *_ = await planned(rig)
        return await check(rig, trip_id), await get(trip_id)

    state, doc = run_async(go())
    assert state.status == "no_fix" and state.proposal is None and len(state.wet) == 1
    assert "no swap" in state.message and doc["version_count"] == 0


def test_dismissing_a_proposal_means_it_is_not_offered_again_for_the_same_forecast(rig, run_async):
    rig["forecast"] = forecast_of(MORNING_RAIN)

    async def go():
        trip_id, *_ = await planned(rig)
        first = await check(rig, trip_id)
        async with client() as http:
            dismissed = (await http.post(f"/api/trips/{trip_id}/weather/dismiss")).json()
        again = await check(rig, trip_id, force=True)
        rig["forecast"] = forecast_of(hourly({range(9, 14): 95}))  # the forecast got worse
        changed = await check(rig, trip_id, force=True)
        return first, dismissed, again, changed

    first, dismissed, again, changed = run_async(go())
    assert first.status == "proposal"
    assert (
        dismissed["weather"]["status"] == "dismissed" and dismissed["weather"]["proposal"] is None
    )
    assert again.status == "dismissed" and again.proposal is None
    assert changed.status == "proposal"  # a different forecast is a different question


def test_a_check_is_reused_for_a_few_hours_unless_forced(rig, run_async):
    async def go():
        trip_id, *_ = await planned(rig)
        await check(rig, trip_id)
        await check(rig, trip_id)
        n = len(rig["calls"])
        await check(rig, trip_id, force=True)
        return n, len(rig["calls"])

    assert run_async(go()) == (1, 2)


def test_a_trip_more_than_16_days_away_is_not_looked_up(rig, run_async):
    rig["today"] = date(2026, 11, 1)

    async def go():
        trip_id, *_ = await planned(rig)
        return await check(rig, trip_id)

    state = run_async(go())
    assert state.status == "not_in_range" and rig["calls"] == []


def test_a_failing_forecast_is_reported_not_raised(rig, run_async):
    rig["forecast"] = RuntimeError("open-meteo is down")

    async def go():
        trip_id, *_ = await planned(rig)
        return await check(rig, trip_id)

    assert run_async(go()).status == "unavailable"


def test_a_trip_that_cannot_be_edited_is_skipped(rig, run_async):
    async def go():
        trip_id = await create_and_finish()
        rig["db"]["trips"].docs[trip_id].pop("plan_data")
        return await check(rig, trip_id), await get(trip_id)

    state, doc = run_async(go())
    assert state is None and doc["weather"] is None


# ---- the daily job and the API ----


def test_the_daily_job_checks_only_trips_that_start_soon(rig, run_async):
    rig["forecast"] = forecast_of(MORNING_RAIN)

    async def go():
        soon, *_ = await planned(rig)
        later = await create_and_finish(start_date="2027-03-01", end_date="2027-03-02")
        checked = await rig["watcher"].run_daily()
        return soon, later, checked, await get(soon), await get(later)

    soon, later, checked, soon_doc, later_doc = run_async(go())
    assert checked == 1
    assert soon_doc["weather"]["status"] == "proposal" and later_doc["weather"] is None


def test_opening_a_trip_runs_a_check_through_the_api(rig, run_async):
    rig["forecast"] = forecast_of(MORNING_RAIN)

    async def go():
        trip_id, *_ = await planned(rig)
        async with client() as http:
            first = await http.post(f"/api/trips/{trip_id}/weather/check")
            missing = await http.post("/api/trips/nope/weather/check")
        return first, missing

    first, missing = run_async(go())
    assert first.status_code == 200 and first.json()["weather"]["status"] == "proposal"
    proposal = first.json()["weather"]["proposal"]
    assert [o["op"] for o in proposal["operations"]] == ["move", "move"]
    assert proposal["wet"][0]["rain_pct"] == 80 and missing.status_code == 404


def test_the_staging_fixture_makes_every_day_wet_in_the_visit_hours():
    from datetime import date

    from app.tools.forecast_fixture import rain_forecast

    fc = rain_forecast(26.9, 75.8, date(2026, 12, 20), date(2026, 12, 22))

    assert [d.date for d in fc.days] == ["2026-12-20", "2026-12-21", "2026-12-22"]
    assert all(d.hourly_rain_pct[10] >= 60 > d.hourly_rain_pct[3] for d in fc.days)
