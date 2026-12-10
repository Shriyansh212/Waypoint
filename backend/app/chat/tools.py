"""The tools the chat agent may call. Each returns plain data, never instructions.

`get_trip` and `get_weather` read what we already hold for the trip. `search_guide` is the
only one that returns third-party text (Wikivoyage), so its output is the prompt-injection
surface; see agent.py for how it is fenced.

`modify_plan` and `find_places` are about changing the plan. Neither changes anything:
`modify_plan` asks the trip editor what an edit WOULD do and remembers the last one that works
as a proposal; the traveller applies it with a button, through PATCH /items, the same code path
as any other edit. The model names places by short refs ("p3" a stop, "x1" a left-out place,
"c2" a place found this turn); code maps them to real ids, so the model never types an id.
"""

import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import TypeAdapter, ValidationError

from app.chat.schemas import ChatOp
from app.data.interests import INTEREST_CATEGORIES
from app.models.climate import Forecast
from app.models.edit import AddOp, EditOp, MoveOp, PinOp, RemoveOp
from app.models.place import Place
from app.models.wiki import WikiSection
from app.tools.wikivoyage import MAX_SECTION_CHARS, rank_sections

GUIDE_RESULTS = 5
MAX_TRIP_JSON_CHARS = 14_000
MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]  # fmt: skip

FIND_RESULTS = 8
SectionsFn = Callable[[str], Awaitable[list[WikiSection]]]
FindPlacesFn = Callable[[str, str], Awaitable[list[Place]]]  # (city, category) -> places
_EDIT_OP = TypeAdapter(EditOp)
ForecastFn = Callable[[float, float, date, date], Awaitable[Forecast]]


def _hhmm(value: str | None) -> str | None:
    return value[:5] if value else None


def assign_refs(result: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """({ref: place_id}, {place_id: ref}) for every stop ("p1"...) and left-out place ("x1"...),
    in plan order, so the same plan always gets the same refs."""
    by_ref: dict[str, str] = {}
    by_id: dict[str, str] = {}
    for day in result["days"]:
        for stop in day["stops"]:
            if stop["place_id"] not in by_id:
                ref = f"p{len(by_id) + 1}"
                by_id[stop["place_id"]], by_ref[ref] = ref, stop["place_id"]
    for i, dropped in enumerate(result["dropped"], start=1):
        if dropped["place_id"] not in by_id:
            by_id[dropped["place_id"]], by_ref[f"x{i}"] = f"x{i}", dropped["place_id"]
    return by_ref, by_id


def plan_view(
    request: dict[str, Any], result: dict[str, Any], refs: dict[str, str] | None = None
) -> dict[str, Any]:
    """A compact, readable copy of the plan. The stored result carries map geometry and debug
    data the assistant has no use for, and would not fit in a prompt."""
    places = {p["id"]: p for p in result["places"]}
    entries = {e["place_id"]: e for e in result["shortlist"]}
    texts = result.get("texts") or {}
    tips, intros = texts.get("place_tips") or {}, texts.get("day_intros") or {}
    hours_label = {
        "verified": "verified",
        "open_access_assumed": "assumed open (open-access place)",
        "unknown": "unverified",
    }

    refs = refs if refs is not None else assign_refs(result)[1]
    first = date.fromisoformat(request["start_date"])
    days = []
    for day in result["days"]:
        n = (date.fromisoformat(day["date"]) - first).days + 1  # the number edits use
        stops = []
        for i, s in enumerate(day["stops"], start=1):
            place, entry = places.get(s["place_id"], {}), entries.get(s["place_id"], {})
            stops.append(
                {
                    "ref": refs.get(s["place_id"]),
                    "n": i,
                    "name": place.get("name") or entry.get("name"),
                    "priority": entry.get("priority"),
                    "must_do": entry.get("must_do", False),
                    "arrive": _hhmm(s["arrive"]),
                    "visit_starts": _hhmm(s["start"]),
                    "leaves": _hhmm(s["depart"]),
                    "drive_min_from_previous": s["travel_min_from_previous"],
                    "est_cost_usd": entry.get("est_cost"),
                    "opening_hours": hours_label.get(place.get("hours_confidence"), "unverified"),
                    "tip": tips.get(s["place_id"]),
                }
            )
        lunch = day.get("lunch")
        days.append(
            {
                "day": n,
                "date": day["date"],
                "intro": intros.get(f"day:{day['date']}"),
                "leaves_stay": _hhmm(day["hotel_depart"]),
                "back_at_stay": _hhmm(day["hotel_return"]),
                "lunch": {"from": _hhmm(lunch["start"]), "to": _hhmm(lunch["end"])}
                if lunch
                else None,
                "driving_min_total": day["travel_min"],
                "stops": stops,
            }
        )

    stay = result.get("stay")
    checks = result["checks"]
    errors = [c["message"] for c in checks["items"] if c["severity"] == "error"]
    warnings = [c["message"] for c in checks["items"] if c["severity"] == "warning"]
    view = {
        "trip": {
            "destination": request.get("destination"),
            "city": result.get("city"),
            "start_date": request["start_date"],
            "end_date": request["end_date"],
            "travellers": request.get("travellers", 1),
            "pace": request.get("pace"),
            "budget_usd": request.get("budget"),
            "interests": request.get("interests", []),
            "must_do": request.get("must_do", []),
        },
        "days": days,
        "stay": stay
        and {
            "name": stay["hotel"]["name"],
            "booking_links": [{"site": link["site"], "url": link["url"]} for link in stay["links"]],
            "note": "booking links are searches; prices and availability are not known",
        },
        "left_out": [
            {
                "ref": refs.get(d["place_id"]),
                "name": entries.get(d["place_id"], {}).get("name")
                or places.get(d["place_id"], {}).get("name", d["place_id"]),
                "reason": d["reason"],
                "was_must_do": d["must_do"],
            }
            for d in result["dropped"]
        ],
        "must_dos_not_found": result["unmatched_must_dos"],
        "checks": {
            "passed": checks["passed"],
            "total": checks["total"],
            "problems": errors,
            "warnings": warnings,
        },
        "estimated_total_usd": result["estimated_cost_usd"],
        "cost_note": "all costs are rough estimates by the planner, not prices",
    }
    return view


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    a = (
        math.sin((lat2 - lat1) * p / 2) ** 2
        + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(a))


def trip_links(view: dict[str, Any]) -> set[str]:
    """URLs that came from our own data and may appear in an answer."""
    stay = view.get("stay") or {}
    return {link["url"] for link in stay.get("booking_links", [])}


def guide_chunks(
    sections: list[WikiSection], question: str, first_id: int
) -> list[tuple[str, WikiSection]]:
    """The best GUIDE_RESULTS sections for `question`, numbered g<first_id>, g<first_id+1>..."""
    ranked = rank_sections(sections, question, GUIDE_RESULTS)
    return [
        (f"g{first_id + i}", s.model_copy(update={"text": s.text[:MAX_SECTION_CHARS]}))
        for i, s in enumerate(ranked)
    ]


def climate_view(result: dict[str, Any], month: int) -> dict[str, Any] | None:
    climate = result.get("climate")
    if not climate:
        return None
    return {
        "kind": "climate_average",
        "note": (
            f"Typical conditions, not a forecast: averages for {MONTHS[month - 1]} over "
            f"{climate['years'][0]}-{climate['years'][1]}."
        ),
        "month": MONTHS[month - 1],
        "typical_high_c": round(climate["avg_max_c"]),
        "typical_low_c": round(climate["avg_min_c"]),
        "rainy_days_in_month": round(climate["rainy_days"]),
        "average_monthly_rain_mm": round(climate["avg_rain_mm"]),
        "most_comfortable_months": [MONTHS[m - 1] for m in climate["best_months"]],
    }


def forecast_view(fc: Forecast) -> dict[str, Any]:
    return {
        "kind": "forecast",
        "note": "Open-Meteo forecast for the trip days that are within 16 days from today.",
        "days": [d.model_dump() for d in fc.days],
    }


@dataclass
class ToolContext:
    request: dict[str, Any]
    result: dict[str, Any]
    sections: SectionsFn
    forecast: ForecastFn
    today: date
    # Editing. Both are optional: without them the assistant can read the plan but not propose.
    preview: Callable[[list[EditOp]], Awaitable[Any]] | None = None
    find_places: FindPlacesFn | None = None
    view: dict[str, Any] = field(init=False)
    refs: dict[str, str] = field(init=False)  # ref -> place id
    names: dict[str, str] = field(init=False)  # place id -> name
    proposal: dict[str, Any] | None = field(default=None, init=False)
    _sections_cache: list[WikiSection] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.refs, ids = assign_refs(self.result)
        self.view = plan_view(self.request, self.result, ids)
        self.names = {e["place_id"]: e["name"] for e in self.result["shortlist"]}
        self.names |= {p["id"]: p["name"] for p in self.result["places"]}

    # ---- changing the plan: look, check, propose; never apply ------------------------------

    def resolve(self, ops: list[ChatOp]) -> list[EditOp]:
        """The model's operations as real ones. A ref we did not hand out is an error, so the
        model cannot reach a place it was not shown. Raises ValueError with a message for it."""
        out: list[EditOp] = []
        for op in ops:
            if op.place_id not in self.refs:
                raise ValueError(
                    f"unknown place {op.place_id!r}: use a ref from get_trip or find_places"
                )
            data: dict[str, Any] = {"op": op.op, "place_id": self.refs[op.place_id]}
            for key in ("day", "position", "duration_min"):
                if getattr(op, key) is not None:
                    data[key] = getattr(op, key)
            if op.op == "pin":
                data["time"] = op.time  # None unpins
            try:
                out.append(_EDIT_OP.validate_python(data))
            except ValidationError as exc:
                first = exc.errors()[0]
                raise ValueError(
                    f"bad {op.op} operation: {first['loc'][-1]}: {first['msg']}"
                ) from exc
        return out

    def ref_of(self, place_id: str) -> str:
        return next((r for r, pid in self.refs.items() if pid == place_id), place_id)

    def describe(self, op: EditOp) -> str:
        """One plain sentence for an operation, written by code from the operation itself."""
        name = self.names.get(op.place_id, op.place_id)
        if isinstance(op, MoveOp):
            where = f", as stop {op.position}" if op.position else ""
            return f"Move {name} to day {op.day}{where}"
        if isinstance(op, RemoveOp):
            return f"Remove {name} from the plan"
        if isinstance(op, AddOp):
            return f"Add {name} to day {op.day} ({op.duration_min} min)"
        assert isinstance(op, PinOp)
        if op.time is None:
            return f"Let {name} start whenever suits the day (remove its pinned time)"
        return f"Start {name} at {op.time:%H:%M}" + (f" on day {op.day}" if op.day else "")

    def city_for_search(self, asked: str | None) -> str:
        legs = [leg["city"] for leg in (self.request.get("legs") or [])]
        if asked:
            hit = next((c for c in legs if asked.lower() in c.lower()), None)
            return hit or asked
        return (
            legs[0] if legs else (self.request.get("destination") or self.result.get("city") or "")
        )

    async def search_places(self, category: str, city: str | None) -> list[dict[str, Any]]:
        """Candidates for a category, as refs c1, c2... Raises ValueError for an unknown one."""
        if self.find_places is None:
            raise ValueError("searching for places is not available")
        if category not in INTEREST_CATEGORIES:
            raise ValueError(
                f"unknown category {category!r}; valid: {', '.join(sorted(INTEREST_CATEGORIES))}"
            )
        found = await self.find_places(self.city_for_search(city), category)
        have = set(self.refs.values())
        stay = self.result.get("stay") or {}
        out = []
        for place in found:
            if place.id in have:
                continue
            ref = f"c{sum(r.startswith('c') for r in self.refs) + 1}"
            self.refs[ref] = place.id
            self.names[place.id] = place.name
            row: dict[str, Any] = {
                "ref": ref,
                "name": place.name,
                "categories": place.categories[:2],
                "opening_hours": "verified"
                if place.hours_confidence == "verified"
                else "unverified",
            }
            if stay.get("lat") is not None:
                row["km_from_stay"] = round(_km(stay["lat"], stay["lon"], place.lat, place.lon), 1)
            out.append(row)
            if len(out) >= FIND_RESULTS:
                break
        return out

    def get_trip(self) -> str:
        text = json.dumps(self.view, ensure_ascii=False, separators=(",", ":"))
        return text[:MAX_TRIP_JSON_CHARS]

    async def guide_sections(self) -> list[WikiSection]:
        if self._sections_cache is None:
            city = (self.result.get("city") or self.request.get("destination") or "").split(",")[0]
            self._sections_cache = await self.sections(city.strip())
        return self._sections_cache

    async def get_weather(self) -> str:
        start = date.fromisoformat(self.request["start_date"])
        end = date.fromisoformat(self.request["end_date"])
        climate = self.result.get("climate")
        stay = self.result.get("stay") or {}
        lat = (climate or {}).get("lat") or stay.get("lat")
        lon = (climate or {}).get("lon") or stay.get("lon")
        if lat is None or lon is None:
            return json.dumps({"error": "No location is known for this trip."})
        if 0 <= (start - self.today).days <= 16:
            try:
                return json.dumps(forecast_view(await self.forecast(lat, lon, start, end)))
            except Exception as exc:  # noqa: BLE001 - fall back to averages, say why
                fallback = climate_view(self.result, start.month)
                if fallback:
                    fallback["note"] += (
                        f" (The forecast is unavailable right now: {type(exc).__name__}.)"
                    )
                    return json.dumps(fallback)
                return json.dumps({"error": "Weather data is unavailable right now."})
        view = climate_view(self.result, start.month)
        return json.dumps(view or {"error": "No weather data is available for this trip."})
