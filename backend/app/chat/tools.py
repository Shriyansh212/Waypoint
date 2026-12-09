"""The three tools the chat agent may call. Each returns plain data, never instructions.

`get_trip` and `get_weather` read what we already hold for the trip. `search_guide` is the
only one that returns third-party text (Wikivoyage), so its output is the prompt-injection
surface; see agent.py for how it is fenced.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.models.climate import Forecast
from app.models.wiki import WikiSection
from app.tools.wikivoyage import MAX_SECTION_CHARS, rank_sections

GUIDE_RESULTS = 5
MAX_TRIP_JSON_CHARS = 14_000
MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]  # fmt: skip

SectionsFn = Callable[[str], Awaitable[list[WikiSection]]]
ForecastFn = Callable[[float, float, date, date], Awaitable[Forecast]]


def _hhmm(value: str | None) -> str | None:
    return value[:5] if value else None


def plan_view(request: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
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

    days = []
    for n, day in enumerate(result["days"], start=1):
        stops = []
        for i, s in enumerate(day["stops"], start=1):
            place, entry = places.get(s["place_id"], {}), entries.get(s["place_id"], {})
            stops.append(
                {
                    "n": i,
                    "name": place.get("name") or entry.get("name"),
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
                "name": entries.get(d["place_id"], {}).get("name", d["place_id"]),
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
    view: dict[str, Any] = field(init=False)
    _sections_cache: list[WikiSection] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.view = plan_view(self.request, self.result)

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
