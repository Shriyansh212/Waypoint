"""Fake LLM, fake tools and sample data shared by the graph and API tests."""

import json
import math
import re
from collections import Counter
from datetime import date, datetime, time

from app.graph import GraphDeps, Tools, UserRequest, build_graph, run_trip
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


COORDS = {
    "Jaipur": (26.9124, 75.7873),
    "Agra": (27.1767, 78.0081),
    "Delhi": (28.6139, 77.2090),
}
# minutes by road: Jaipur-Agra takes 4 h (a long hop: the morning is gone), Agra-Delhi 1 h 40
# (a short hop: a morning in Agra, then an evening in Delhi)
ROAD = {("Jaipur", "Agra"): 240.0, ("Agra", "Delhi"): 100.0}


def three_city_tools():
    async def resolve_city(name):
        lat, lon = COORDS[name.split(",")[0]]
        return GeocodeResult(lat=lat, lon=lon, name=name, fetched_at=NOW)

    async def city_route(a, b):
        names = {v: k for k, v in COORDS.items()}
        pair = (names[(a.lat, a.lon)], names[(b.lat, b.lon)])
        return RouteGeometry(
            profile="driving-car",
            coordinates=[(a.lat, a.lon), (b.lat, b.lon)],
            distance_m=ROAD[pair] * 1000,
            duration_min=ROAD[pair],
            fetched_at=NOW,
        )

    tools, calls = make_tools(resolve_city=resolve_city, city_route=city_route)
    return tools, calls
