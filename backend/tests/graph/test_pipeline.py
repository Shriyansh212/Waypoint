"""The planning graph end to end, with a fake LLM and fake tools. No network, no real model."""

import json
import math
import re
from collections import Counter
from datetime import date, datetime, time

from app.graph import GraphDeps, Tools, UserRequest, build_graph, run_trip
from app.graph.nodes import HAIKU, SONNET
from app.graph.schemas import (
    BriefDraft,
    BriefHighlightDraft,
    DayIntroDraft,
    PickDraft,
    PickItem,
    PlaceTipDraft,
    Preferences,
    WriterDraft,
)
from app.models.climate import ClimateSummary
from app.models.geo import GeocodeResult, RouteGeometry, TravelMatrix
from app.models.place import HoursConfidence, HoursWindow, OpeningHours, Place
from app.services.candidates import CandidateSet
from app.tools import NotFoundError, ProviderError
from app.tools.credits import CreditLedger
from app.tools.wikivoyage import split_sections

NOW = datetime(2026, 12, 1)
MONDAY = date(2026, 12, 7)
CITY = GeocodeResult(lat=26.9124, lon=75.7873, name="Jaipur, Rajasthan, India", fetched_at=NOW)


def hours(days: range | list[int], open_="09:00", close="18:00") -> OpeningHours:
    return OpeningHours(
        windows=[
            HoursWindow(weekday=d, open=time.fromisoformat(open_), close=time.fromisoformat(close))
            for d in days
        ]
    )


def place(n: int, name: str, category: str, opening: OpeningHours | None = None) -> Place:
    return Place(
        id=f"geoapify:{n}",
        fetched_at=NOW,
        name=name,
        lat=26.90 + n * 0.004,
        lon=75.78 + n * 0.003,
        categories=[category],
        opening_hours=opening,
        hours_confidence=HoursConfidence.VERIFIED if opening else HoursConfidence.UNKNOWN,
    )


WEEK = hours(range(7))
PLACES = [
    place(1, "City Palace", "tourism.sights", WEEK),
    place(2, "Amber Fort", "tourism.sights", WEEK),
    place(3, "Hawa Mahal", "tourism.sights"),
    place(4, "Jantar Mantar", "tourism.sights", WEEK),
    place(5, "Nahargarh Fort", "tourism.sights"),
    place(6, "Albert Hall Museum", "tourism.sights", WEEK),
    place(7, "Laxmi Misthan Bhandar", "catering.restaurant", WEEK),
    place(8, "Chokhi Dhani", "catering.restaurant"),
    place(9, "Tapri Central", "catering.cafe", WEEK),
    place(10, "Weekend Fort", "tourism.sights", hours([5, 6])),  # open Sat/Sun only
]
LODGING = [
    place(101, "Hotel Near Centre", "accommodation.hotel").model_copy(
        update={"lat": 26.92, "lon": 75.80}  # inside the cluster of PLACES
    ),
    place(102, "Far Hotel", "accommodation.hotel").model_copy(update={"lat": 27.2, "lon": 76.0}),
]


def candidate_set() -> CandidateSet:
    ids = [p.id for p in PLACES]
    return CandidateSet(
        city=CITY,
        places=PLACES,
        by_interest={"history": ids[:6] + [ids[9]], "food": ids[6:9]},
        city_cache="hit",
        category_cache={},
        credits=CreditLedger(),
    )


# ---- fakes ----------------------------------------------------------------


class FakeLLM:
    """Answers by schema. A list is consumed in order, the last item repeating."""

    def __init__(self, **handlers):
        self.handlers = {
            schema: handlers[schema.__name__] for schema in _SCHEMAS if schema.__name__ in handlers
        }
        self.calls: list[tuple[str, str | None, str]] = []

    async def generate_structured(self, prompt, schema, *, model=None):
        self.calls.append((schema.__name__, model, prompt))
        handler = self.handlers.get(schema)
        assert handler is not None, f"unexpected LLM call for {schema.__name__}"
        if isinstance(handler, list):
            handler = handler.pop(0) if len(handler) > 1 else handler[0]
        return handler(prompt)

    def prompts(self, schema_name: str) -> list[str]:
        return [p for name, _, p in self.calls if name == schema_name]

    def models(self, schema_name: str) -> list[str | None]:
        return [m for name, m, _ in self.calls if name == schema_name]


_SCHEMAS = (Preferences, BriefDraft, PickDraft, WriterDraft)


def pick(*names: str, cost: float | None = 5.0, priority: int = 3, duration: int = 60):
    def handler(prompt: str) -> PickDraft:
        table = {name: pid for pid, name in re.findall(r"^(p\d\d) \| (.+?) \|", prompt, re.M)}
        return PickDraft(
            picks=[
                PickItem(
                    id=table[n],
                    duration_min=duration,
                    priority=priority,
                    est_cost=cost,
                    reason=f"Worth seeing: {n}",
                )
                for n in names
            ]
        )

    return handler


def brief(prompt: str) -> BriefDraft:
    return BriefDraft(
        summary="A pink city of forts.",
        highlights=[
            BriefHighlightDraft(text="Start early at the forts.", section_id="s1"),
            BriefHighlightDraft(text="Invented source.", section_id="s99"),
        ],
    )


def writer(prompt: str) -> WriterDraft:
    days = re.findall(r"id=(day:\d{4}-\d{2}-\d{2})", prompt)
    first_place = re.findall(r"id=(geoapify:\d+)", prompt)[0]
    return WriterDraft(
        day_intros=[DayIntroDraft(id=d, text=f"Intro for {d}") for d in days]
        + [DayIntroDraft(id="day:1999-01-01", text="ghost day")],
        tips=[
            PlaceTipDraft(id=first_place, text="Go early. " + "x" * 2000),
            PlaceTipDraft(id="geoapify:424242", text="ghost place"),
        ],
        packing_list=["Sunscreen", "Water bottle"],
    )


def haversine_matrix(points) -> TravelMatrix:
    def minutes(a, b):
        if a is b:
            return 0.0
        dlat, dlon = (a.lat - b.lat) * 111_000, (a.lon - b.lon) * 100_000
        return math.hypot(dlat, dlon) / 500  # 30 km/h

    grid = [[minutes(a, b) for b in points] for a in points]
    return TravelMatrix(profile="driving-car", minutes=grid, distance_m=grid, fetched_at=NOW)


def make_tools(**override) -> tuple[Tools, Counter]:
    calls: Counter = Counter()
    sections = split_sections(
        "Jaipur",
        json.load(open("tests/fixtures/wikivoyage_jaipur.1.json", encoding="utf-8"))["query"][
            "pages"
        ]["16067"]["extract"],
    )

    async def resolve_city(name):
        calls["resolve_city"] += 1
        return CITY

    async def find_candidates(city, interests):
        calls["find_candidates"] += 1
        return candidate_set()

    async def climate(lat, lon, month):
        calls["climate"] += 1
        return ClimateSummary(
            lat=lat,
            lon=lon,
            month=month,
            avg_max_c=24,
            avg_min_c=9,
            avg_rain_mm=4,
            rainy_days=1,
            best_months=[11, 12, 1],
            monthly=[],
            years=(2015, 2024),
            fetched_at=NOW,
        )

    async def search_lodging(lat, lon):
        calls["search_lodging"] += 1
        return LODGING

    async def travel_matrix(points, profile):
        calls["travel_matrix"] += 1
        return haversine_matrix(points)

    async def route_geometry(points, profile):
        calls["route_geometry"] += 1
        return RouteGeometry(
            profile=profile,
            coordinates=[(p.lat, p.lon) for p in points],
            distance_m=1000,
            duration_min=10,
            fetched_at=NOW,
        )

    async def wikivoyage(city):
        calls["wikivoyage"] += 1
        return sections

    tools = Tools(
        resolve_city=resolve_city,
        find_candidates=find_candidates,
        climate=climate,
        search_lodging=search_lodging,
        travel_matrix=travel_matrix,
        route_geometry=route_geometry,
        wikivoyage=wikivoyage,
    )
    for name, fn in override.items():
        setattr(tools, name, fn)
    return tools, calls


def request(**kw) -> UserRequest:
    base = dict(
        destination="Jaipur",
        start_date=MONDAY,
        end_date=date(2026, 12, 8),
        interests=["history", "food"],
    )
    return UserRequest(**{**base, **kw})


def run(run_async, llm, req, tools=None):
    tools = tools or make_tools()[0]
    graph = build_graph(GraphDeps(llm=llm, tools=tools, schedule_time_limit_s=1))
    return run_async(run_trip(graph, req))


EIGHT = (
    "City Palace",
    "Amber Fort",
    "Hawa Mahal",
    "Jantar Mantar",
    "Nahargarh Fort",
    "Albert Hall Museum",
    "Laxmi Misthan Bhandar",
    "Chokhi Dhani",
)


def stops(state) -> list[str]:
    return [s.place_id for d in state.plan for s in d.stops]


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

    assert state.attempts == 3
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
