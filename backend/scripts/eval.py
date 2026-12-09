"""Compare three ways of planning a trip, scored by the same validator and travel matrix.

Methods
  plain     claude-sonnet-5-5, one prompt, no candidate list, no tools
  grounded  the same model, given the candidate places with their opening hours, no scheduler
  pipeline  our graph (picker + OR-Tools scheduler + validator loop)

The two baselines answer in free text. A structured-output "mapper" step turns that text into
our DayPlan format by mapping place names to candidate ids; a name it cannot map becomes an
`unmapped:<name>` stop, which the validator reports as UNKNOWN_PLACE (a violation).

Run from backend/ (live: Claude, Geoapify, OpenRouteService, Mongo):
    uv run python -m scripts.eval                      # all 30 requests, resumes finished ones
    uv run python -m scripts.eval --only jaipur-1 --limit 2
    uv run python -m scripts.eval --report-only        # re-score stored raw files, no API calls

Raw outputs live in eval/runs/<run>/<request id>/: request, candidates, hotel, matrix, each
method's prompt, raw text, mapped plan, usage and timing. `--report-only` rebuilds the table
from them, so the numbers can be reproduced without spending anything.
"""

import argparse
import asyncio
import json
import re
import sys
import time as clock
from collections import Counter
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.config import get_settings
from app.data.costs import default_cost, default_duration
from app.graph import GraphDeps, UserRequest, build_graph, default_tools, guards, run_trip
from app.models.geo import LatLon, TravelMatrix
from app.models.place import HoursConfidence, Place
from app.planner.llm import LLMUsage, create_llm_client
from app.planning.models import (
    DayPlan,
    Hotel,
    Pace,
    PlaceFacts,
    Severity,
    Stop,
    TripRequest,
    Violation,
    ViolationCode,
)
from app.planning.validator import validate
from app.store.mongo import create_client

ROOT = Path(__file__).resolve().parents[2]
REQUESTS_PATH = ROOT / "eval" / "requests.json"
RUNS_DIR = ROOT / "eval" / "runs"
MODEL = "claude-sonnet-5-5"
METHODS = ("plain", "grounded", "pipeline")
ERROR_RULES = (
    ViolationCode.CLOSED,
    ViolationCode.TRANSFER,
    ViolationCode.DAY_TOO_LONG,
    ViolationCode.BUDGET,
    ViolationCode.MUST_DO_MISSING,
    ViolationCode.UNKNOWN_PLACE,
)
MAX_MATRIX_POINTS = 57  # ORS allows n*n <= 3500
PROFILE = "driving-car"  # what the pipeline's own matrix uses
PROMPT_CANDIDATES = 80  # the pipeline's picker sees at most this many candidates
UNMAPPED = "unmapped:"


# ---- text -> DayPlan -------------------------------------------------------------------


class PlainItinerary(BaseModel):
    """A free-text itinerary wrapped in a field only because our LLM layer returns JSON."""

    text: str


class MappedStop(BaseModel):
    name: str  # as the itinerary wrote it
    candidate_id: str | None = None  # an id from the list, or null when no candidate matches
    start: str | None = None  # "HH:MM" 24-hour, as written; null if the itinerary gave none
    end: str | None = None
    est_cost_usd: float | None = None  # as written, for the whole party; null if none given


class MappedDay(BaseModel):
    day: int = Field(ge=1)
    stops: list[MappedStop]


class MappedPlan(BaseModel):
    days: list[MappedDay]


_CLOCK = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?\s*$", re.I)


def parse_clock(text: str | None) -> int | None:
    """Minutes since midnight from "09:30", "9:30 AM", "14", or None if unreadable."""
    if not text:
        return None
    m = _CLOCK.match(text)
    if not m:
        return None
    hour, minute, meridiem = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if meridiem.startswith("p") and hour < 12:
        hour += 12
    if meridiem.startswith("a") and hour == 12:
        hour = 0
    if hour > 24 or minute > 59:
        return None
    return hour * 60 + minute


def _t(minutes: float) -> time:
    """Clamp to a valid time of day; a plan that runs past midnight stops at 23:59."""
    m = max(0, min(int(round(minutes)), 24 * 60 - 1))
    return time(m // 60, m % 60)


def _travel(matrix: TravelMatrix, a: int, b: int) -> float:
    value = matrix.minutes[a][b]
    return 0.0 if value is None else float(value)


def build_day_plans(
    mapped: MappedPlan,
    dates: list[date],
    hotel: Hotel,
    index_of: dict[str, int],
    places: dict[str, Place],
    matrix: TravelMatrix,
) -> tuple[list[DayPlan], dict[str, float | None], dict[str, Any]]:
    """Convert a mapped itinerary into DayPlans, doing as little as possible on its behalf.

    Returns (plans, {place id: the itinerary's own cost estimate}, notes). Day i of the
    itinerary becomes the request's i-th date; extra days are ignored (noted) and missing days
    are empty. A missing start is the arrival time; a missing end is the category's default
    duration. Hotel departure and return are derived from the first and last stop plus the
    matrix travel time, i.e. the most generous reading of the itinerary.
    """
    by_day = {d.day: d for d in mapped.days}
    costs: dict[str, float | None] = {}
    notes: dict[str, Any] = {
        "extra_days": sorted(d for d in by_day if d > len(dates)),
        "missing_days": [i + 1 for i in range(len(dates)) if i + 1 not in by_day],
        "unmapped": [],
        "duplicate_stops": [],
        "inferred_times": 0,
    }
    seen: set[str] = set()
    plans: list[DayPlan] = []
    for number, day_date in enumerate(dates, start=1):
        stops: list[Stop] = []
        prev_index, prev_end = hotel.matrix_index, 9 * 60  # a day with no times starts at 9
        first_start: int | None = None
        for item in by_day[number].stops if number in by_day else []:
            known = item.candidate_id is not None and item.candidate_id in index_of
            if not known:
                notes["unmapped"].append(item.name)
                place_id = f"{UNMAPPED}{item.name}"
            else:
                place_id = item.candidate_id  # type: ignore[assignment]
                if place_id in seen:
                    notes["duplicate_stops"].append(item.name)
                    continue
                seen.add(place_id)
                if item.est_cost_usd is not None and item.est_cost_usd >= 0:
                    costs[place_id] = item.est_cost_usd
                else:
                    costs.setdefault(place_id, None)

            index = index_of[place_id] if known else prev_index
            travel = _travel(matrix, prev_index, index) if known else 0.0
            start, end = parse_clock(item.start), parse_clock(item.end)
            if start is None:
                notes["inferred_times"] += 1
                start = int(prev_end + travel)
            if end is None or end <= start:
                notes["inferred_times"] += 1
                end = start + (default_duration(places[place_id]) if known else 60)
            stops.append(
                Stop(
                    place_id=place_id,
                    arrive=_t(max(prev_end + travel, 0)),
                    start=_t(start),
                    depart=_t(end),
                    travel_min_from_previous=int(round(travel)),
                )
            )
            if first_start is None:
                first_start = start - int(round(travel))
            if known:
                prev_index = index
            prev_end = end

        mapped_stops = [s for s in stops if not s.place_id.startswith(UNMAPPED)]
        last_back = _travel(matrix, prev_index, hotel.matrix_index) if mapped_stops else 0.0
        depart = first_start if first_start is not None else 9 * 60
        # leave the hotel `travel` minutes before the first stop starts (first_start already
        # has that subtracted); return after the last stop plus the trip back
        plans.append(
            DayPlan(
                date=day_date,
                hotel_id=hotel.id,
                hotel_depart=_t(depart),
                hotel_return=_t(prev_end + last_back) if stops else _t(depart),
                stops=stops,
                lunch=None,
                travel_min=int(sum(s.travel_min_from_previous for s in stops) + round(last_back)),
            )
        )
    return plans, costs, notes


# ---- scoring ----------------------------------------------------------------------------


def facts_for(
    stop_ids: set[str],
    places: dict[str, Place],
    index_of: dict[str, int],
    costs: dict[str, float | None],
    travellers: int,
) -> dict[str, PlaceFacts]:
    """What the validator knows about each place; the cost is the method's own estimate."""
    out: dict[str, PlaceFacts] = {}
    for pid in stop_ids:
        if pid not in index_of:
            continue
        place = places[pid]
        cost = costs.get(pid)
        out[pid] = PlaceFacts(
            id=pid,
            name=place.name,
            matrix_index=index_of[pid],
            opening_hours=place.opening_hours,
            hours_confidence=place.hours_confidence,
            estimated_cost=default_cost(place) * travellers if cost is None else cost,
        )
    return out


def count_by_rule(violations: list[Violation]) -> dict[str, int]:
    counts: Counter[str] = Counter(v.code.value for v in violations if v.severity == Severity.ERROR)
    return {rule.value: counts.get(rule.value, 0) for rule in ERROR_RULES}


def warnings_count(violations: list[Violation]) -> int:
    return sum(1 for v in violations if v.severity == Severity.WARNING)


# ---- the markdown report ----------------------------------------------------------------


def summarize(results: dict[str, list[dict[str, Any]]]) -> str:
    """results[method] = one record per request: {"ok", "rules", "warnings", "seconds",
    "cost_usd", "calls", "tokens"}. A run that produced no plan counts as failed."""
    n_requests = max((len(v) for v in results.values()), default=0)
    rows = []
    for method in METHODS:
        recs = results.get(method, [])
        planned = [r for r in recs if r["ok"]]
        row: dict[str, Any] = {"method": method, "recs": recs, "planned": planned}
        row["rules"] = {
            rule.value: sum(r["rules"][rule.value] for r in planned) for rule in ERROR_RULES
        }
        row["clean"] = sum(1 for r in planned if sum(r["rules"].values()) == 0)
        row["warnings"] = sum(r["warnings"] for r in planned)
        rows.append(row)

    def mean(method_rec: list[dict[str, Any]], key: str) -> float:
        vals = [r[key] for r in method_rec if r.get(key) is not None]
        return sum(vals) / len(vals) if vals else float("nan")

    head = "| Method | " + " | ".join(r.value for r in ERROR_RULES) + " | all errors |"
    lines = [
        f"### Errors per plan, by rule ({n_requests} requests)",
        "",
        head,
        "|---|" + "---:|" * (len(ERROR_RULES) + 1),
    ]
    for row in rows:
        planned = row["planned"]
        per_plan = [
            f"{row['rules'][rule.value] / len(planned):.2f}" if planned else "n/a"
            for rule in ERROR_RULES
        ]
        total = sum(row["rules"].values()) / len(planned) if planned else float("nan")
        lines.append(f"| {row['method']} | " + " | ".join(per_plan) + f" | {total:.2f} |")

    lines += [
        "",
        "### Summary",
        "",
        "| Method | plans produced | zero-error plans | % zero-error (of all requests) | "
        "unverified-hours warnings per plan | avg time per trip (s) | "
        "avg LLM cost per trip (USD) | avg LLM calls |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        recs, planned = row["recs"], row["planned"]
        pct = 100 * row["clean"] / len(recs) if recs else float("nan")
        warn = row["warnings"] / len(planned) if planned else float("nan")
        lines.append(
            f"| {row['method']} | {len(planned)}/{len(recs)} | {row['clean']} | {pct:.0f}% | "
            f"{warn:.1f} | {mean(recs, 'seconds'):.0f} | {mean(recs, 'cost_usd'):.3f} | "
            f"{mean(recs, 'calls'):.1f} |"
        )
    lines += [
        "",
        "Zero-error % is over every request: a run that produced no plan counts as not clean.",
        "Rates in the first table are per plan produced. Cost is as reported by the LLM client "
        "(the CLI adds its own prompt tokens per call, so it overstates cost, most for the "
        "multi-call pipeline). Baseline time and cost cover generation only, not the mapper.",
    ]
    return "\n".join(lines)


# ---- prompts ----------------------------------------------------------------------------

_PACE_TEXT = {
    Pace.RELAXED: "relaxed: about 3 stops per day, a day of at most 8 hours",
    Pace.BALANCED: "balanced: 4 to 5 stops per day, a day of at most 10 hours",
    Pace.PACKED: "packed: 6 stops per day, a day of at most 12 hours",
}


def _request_lines(req: UserRequest, dates: list[date], hotel_name: str) -> str:
    days = "\n".join(f"  Day {i}: {d:%A %Y-%m-%d}" for i, d in enumerate(dates, start=1))
    lines = [
        f"Plan a {len(dates)}-day trip to {req.destination} for {req.travellers} traveller(s).",
        f"Days:\n{days}",
        f"Interests: {', '.join(req.interests)}.",
        f"Pace: {_PACE_TEXT[req.pace or Pace.BALANCED]}.",
        f"Hotel (start and end every day here): {hotel_name}.",
    ]
    if req.budget:
        lines.append(
            f"Budget: ${req.budget:.0f} in total for the whole party; add up your estimated "
            "costs and keep them under it."
        )
    if req.must_do:
        lines.append(f"MUST-DO places (every one must appear): {', '.join(req.must_do)}.")
    return "\n".join(lines)


_FORMAT = """Rules: only visit a place while it is open; allow realistic travel time between
places (by car or taxi); keep each day within the pace's maximum length, counted from leaving
the hotel to getting back.
Answer as plain text, one block per day, one line per place to visit (do not list meals
or rests as lines; lunch is handled separately), exactly like:
  09:30-11:00 Place name - est. cost $X (whole party, 0 if free)
Use 24-hour times. Do not add commentary."""


def plain_prompt(req: UserRequest, dates: list[date], hotel_name: str) -> str:
    return f"{_request_lines(req, dates, hotel_name)}\n{_FORMAT}"


def grounded_prompt(
    req: UserRequest,
    dates: list[date],
    hotel_name: str,
    view: list[tuple[str, Place, list[str]]],
) -> str:
    rows = []
    for _short, place, _interests in view:
        if place.hours_confidence == HoursConfidence.VERIFIED and place.opening_hours_raw:
            hours = f"hours: {place.opening_hours_raw}"
        else:
            hours = "hours: unknown"
        rows.append(f"- {place.name} | {place.lat:.5f},{place.lon:.5f} | {hours}")
    return (
        f"{_request_lines(req, dates, hotel_name)}\n\n"
        "Choose ONLY from these candidate places (name | latitude,longitude | opening hours):\n"
        + "\n".join(rows)
        + f"\n\n{_FORMAT}"
    )


def mapper_prompt(text: str, candidates: list[tuple[str, Place]]) -> str:
    listing = "\n".join(f"{cid} | {p.name}" for cid, p in candidates)
    return f"""Convert this itinerary into structured data. Do not change, fix or improve it.
Skip meal and rest lines; they are not places to visit.
For every other stop, in the order written, give: the name as written; the id of the candidate
place it refers to, or null if no candidate is clearly the same place; the start and end
times as written in 24-hour HH:MM (null if the itinerary gives none); the estimated cost in
US dollars as written (null if none given). Number days from 1 as the itinerary does.
Use null for the id when unsure; never guess an id.

CANDIDATES (id | name):
{listing}

ITINERARY:
{text}"""


# ---- the live run -----------------------------------------------------------------------


class UsageBox:
    """Collects the usage events of one method's LLM calls and counts the calls themselves.

    The CLI can report several usage entries for one call (one per model it touched), so the
    call count comes from `wrap`, not from the number of entries.
    """

    def __init__(self) -> None:
        self.items: list[LLMUsage] = []
        self.calls = 0

    def wrap(self, llm: Any) -> Any:
        box = self

        class _Counting:
            async def generate_structured(self, prompt, schema, *, model=None):
                box.calls += 1
                return await llm.generate_structured(prompt, schema, model=model)

        return _Counting()

    def __call__(self, usage: LLMUsage) -> None:
        self.items.append(usage)

    def totals(self) -> dict[str, Any]:
        costs = [u.cost_usd for u in self.items if u.cost_usd is not None]
        return {
            "calls": self.calls,
            "cost_usd": sum(costs) if costs else None,
            "tokens": sum(u.input_tokens + u.output_tokens for u in self.items),
        }


def _dump(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, indent=2, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _centroid_hotel(places: list[Place], city_name: str) -> tuple[Hotel, LatLon]:
    lat = sum(p.lat for p in places) / len(places)
    lon = sum(p.lon for p in places) / len(places)
    return Hotel(id="centre", name=f"{city_name} city centre", matrix_index=0), LatLon(
        lat=lat, lon=lon
    )


async def run_request(spec: dict[str, Any], out: Path, tools, settings, mapper_model: str) -> None:
    """Run all three methods for one request and write every raw artefact to `out`."""
    req = UserRequest(**{k: v for k, v in spec.items() if k != "id"})
    _dump(out / "request.json", spec)

    # 1. the pipeline first: its candidates and stay are shared by every method
    box = UsageBox()
    llm = create_llm_client(settings, on_usage=box)
    started = clock.monotonic()
    state = None
    error = None
    try:
        state = await run_trip(build_graph(GraphDeps(llm=box.wrap(llm), tools=tools)), req)
    except Exception as exc:  # noqa: BLE001 - a failed run is a result, not a crash
        error = f"{type(exc).__name__}: {exc}"
    pipeline_seconds = clock.monotonic() - started

    candidates = state.candidates if state and state.candidates else None
    if candidates is None:
        try:
            candidates = await tools.find_candidates(req.destination, req.interests)
        except Exception as exc:  # noqa: BLE001
            _dump(out / "setup_error.txt", f"no candidates: {exc}")
            return
    places = {p.id: p for p in candidates.places if p.name.strip()}
    pace = (state.request.pace if state and state.request.pace else req.pace) or Pace.BALANCED
    req = req.model_copy(update={"pace": pace})
    dates = [req.start_date + timedelta(days=i) for i in range(req.n_days)]  # type: ignore[operator]

    if state and state.stay:
        hotel, hotel_pt = state.stay.hotel, LatLon(lat=state.stay.lat, lon=state.stay.lon)
    else:
        hotel, hotel_pt = _centroid_hotel(list(places.values()), req.destination)
    hotel = Hotel(id=hotel.id, name=hotel.name, matrix_index=0)

    must_map, _unmatched = guards.resolve_must_dos(req.must_do, list(places.values()))
    must_ids = list(must_map.values())

    # 2. the two baselines
    view = guards.candidate_view(list(places.values()), candidates.by_interest, first=must_ids)[
        :PROMPT_CANDIDATES
    ]
    cand_list = [(f"c{n:03d}", p) for n, p in enumerate(places.values(), start=1)]
    cid_to_place = {cid: p.id for cid, p in cand_list}

    runs: dict[str, dict[str, Any]] = {}
    for method, prompt in (
        ("plain", plain_prompt(req, dates, hotel.name)),
        ("grounded", grounded_prompt(req, dates, hotel.name, view)),
    ):
        gen_box, map_box = UsageBox(), UsageBox()
        g_llm = gen_box.wrap(create_llm_client(settings, on_usage=gen_box))
        m_llm = map_box.wrap(create_llm_client(settings, on_usage=map_box))
        t0 = clock.monotonic()
        rec: dict[str, Any] = {"prompt": prompt}
        try:
            text = (await g_llm.generate_structured(prompt, PlainItinerary, model=MODEL)).text
            rec["seconds"] = clock.monotonic() - t0
            rec["raw_text"] = text
            m0 = clock.monotonic()
            mapped = await m_llm.generate_structured(
                mapper_prompt(text, cand_list), MappedPlan, model=mapper_model
            )
            rec["mapper_seconds"] = clock.monotonic() - m0
            for d in mapped.days:  # map the mapper's short ids to canonical ids (or None)
                for s in d.stops:
                    s.candidate_id = cid_to_place.get(s.candidate_id or "")
            rec["mapped"] = mapped.model_dump()
        except Exception as exc:  # noqa: BLE001
            rec["error"] = f"{type(exc).__name__}: {exc}"
            rec.setdefault("seconds", clock.monotonic() - t0)
        rec["generation_usage"] = gen_box.totals()
        rec["mapper_usage"] = map_box.totals()
        runs[method] = rec

    runs["pipeline"] = {
        "seconds": pipeline_seconds,
        "generation_usage": box.totals(),
        "status": state.status if state else "crashed",
        "error": error,
        "plan": [d.model_dump(mode="json") for d in state.plan] if state else [],
        "attempts": state.attempts if state else 0,
        "costs": {e.place_id: e.est_cost for e in state.shortlist} if state else {},
    }

    # 3. one travel matrix over the hotel and every place any method used
    used: list[str] = []
    for method in ("plain", "grounded"):
        for d in runs[method].get("mapped", {}).get("days", []):
            used += [s["candidate_id"] for s in d["stops"] if s["candidate_id"]]
    if state:
        used += [s.place_id for d in state.plan for s in d.stops]
    used += must_ids
    ordered = list(dict.fromkeys(i for i in used if i in places))
    matrix_mode = "shared"
    points = [hotel_pt] + [LatLon(lat=places[i].lat, lon=places[i].lon) for i in ordered]
    if len(points) > MAX_MATRIX_POINTS:
        matrix_mode = "truncated"  # recorded; places past the cap are unmapped for scoring
        ordered = ordered[: MAX_MATRIX_POINTS - 1]
        points = points[:MAX_MATRIX_POINTS]
    matrix = await tools.travel_matrix(points, PROFILE)

    _dump(
        out / "context.json",
        {
            "hotel": hotel.model_dump(),
            "hotel_point": hotel_pt.model_dump(),
            "dates": [d.isoformat() for d in dates],
            "pace": pace.value,
            "must_do_ids": must_ids,
            "unmatched_must_dos": _unmatched,  # no candidate: ignored for every method
            "candidates": [  # what the mapper could map to, and the order of the grounded view
                {"cid": cid, "id": p.id, "name": p.name} for cid, p in cand_list
            ],
            "view_ids": [p.id for _s, p, _i in view],
            "matrix_mode": matrix_mode,
            "matrix_places": ordered,  # matrix index n+1 is ordered[n]; 0 is the hotel
            "matrix": matrix.model_dump(mode="json"),
            "places": {
                i: {
                    "name": places[i].name,
                    "lat": places[i].lat,
                    "lon": places[i].lon,
                    "categories": places[i].categories,
                    "hours_raw": places[i].opening_hours_raw,
                    "hours_confidence": places[i].hours_confidence.value,
                    "opening_hours": (
                        places[i].opening_hours.model_dump(mode="json")
                        if places[i].opening_hours
                        else None
                    ),
                }
                for i in ordered
            },
        },
    )
    for method, rec in runs.items():
        _dump(out / f"{method}.json", rec)


# ---- scoring stored runs (no API calls) -------------------------------------------------


def score_request(out: Path, method: str) -> dict[str, Any] | None:
    """Score one stored method run. Returns None when the request's setup failed."""
    if not (out / "context.json").exists():
        return None
    spec = _load(out / "request.json")
    ctx = _load(out / "context.json")
    rec = _load(out / f"{method}.json")
    travellers = spec.get("travellers", 1)
    pace = Pace(ctx["pace"])

    from app.models.place import OpeningHours  # local: only needed when scoring

    places: dict[str, Place] = {}
    for pid, p in ctx["places"].items():
        places[pid] = Place.model_construct(
            id=pid,
            name=p["name"],
            lat=p["lat"],
            lon=p["lon"],
            categories=p["categories"],
            opening_hours_raw=p["hours_raw"],
            opening_hours=OpeningHours.model_validate(p["opening_hours"])
            if p["opening_hours"]
            else None,
            hours_confidence=HoursConfidence(p["hours_confidence"]),
        )
    index_of = {pid: n + 1 for n, pid in enumerate(ctx["matrix_places"])}
    matrix = TravelMatrix.model_validate(ctx["matrix"])
    hotel = Hotel.model_validate(ctx["hotel"])
    dates = [date.fromisoformat(d) for d in ctx["dates"]]

    usage = rec.get("generation_usage", {})
    base = {
        "seconds": rec.get("seconds"),
        "cost_usd": usage.get("cost_usd"),
        "calls": usage.get("calls"),
        "tokens": usage.get("tokens"),
    }

    if method == "pipeline":
        if not rec.get("plan"):
            return {**base, "ok": False, "rules": {}, "warnings": 0, "violations": []}
        plan = [DayPlan.model_validate(d) for d in rec["plan"]]
        costs = rec.get("costs", {})
    else:
        if "mapped" not in rec:
            return {**base, "ok": False, "rules": {}, "warnings": 0, "violations": []}
        plan, costs, _notes = build_day_plans(
            MappedPlan.model_validate(rec["mapped"]), dates, hotel, index_of, places, matrix
        )

    stop_ids = {s.place_id for d in plan for s in d.stops}
    facts = facts_for(stop_ids | set(ctx["must_do_ids"]), places, index_of, costs, travellers)
    request = TripRequest(
        hotel=hotel, pace=pace, budget=spec.get("budget"), must_do_ids=ctx["must_do_ids"]
    )
    violations = validate(plan, request, facts, matrix)
    return {
        **base,
        "ok": True,
        "rules": count_by_rule(violations),
        "warnings": warnings_count(violations),
        "violations": [v.model_dump(mode="json") for v in violations],
    }


def report(run_dir: Path) -> str:
    results: dict[str, list[dict[str, Any]]] = {m: [] for m in METHODS}
    for out in sorted(p for p in run_dir.iterdir() if p.is_dir()):
        if not (out / "context.json").exists():
            continue
        for method in METHODS:
            scored = score_request(out, method)
            if scored is not None:
                results[method].append(scored)
                _dump(out / f"{method}.scored.json", scored)
    return summarize(results)


# ---- CLI --------------------------------------------------------------------------------


async def main(args: argparse.Namespace) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    run_dir = RUNS_DIR / args.run
    run_dir.mkdir(parents=True, exist_ok=True)

    if not args.report_only:
        specs = _load(REQUESTS_PATH)
        if args.only:
            specs = [s for s in specs if s["id"] in args.only]
        if args.limit:
            specs = specs[: args.limit]
        settings = get_settings()
        mongo = create_client(settings)
        tools = default_tools(mongo[settings.mongo_db], settings=settings)
        sem = asyncio.Semaphore(args.concurrency)

        async def one(spec: dict[str, Any]) -> None:
            out = run_dir / spec["id"]
            if (out / "pipeline.json").exists() and not args.force:
                print(f"skip {spec['id']} (already run)")
                return
            async with sem:
                t0 = clock.monotonic()
                try:
                    await run_request(spec, out, tools, settings, args.mapper_model)
                    print(f"done {spec['id']} in {clock.monotonic() - t0:.0f}s", flush=True)
                except Exception as exc:  # noqa: BLE001
                    _dump(out / "run_error.txt", f"{type(exc).__name__}: {exc}")
                    print(f"FAILED {spec['id']}: {exc}", flush=True)

        try:
            await asyncio.gather(*(one(s) for s in specs))
        finally:
            await mongo.close()

    table = report(run_dir)
    _dump(run_dir / "results.md", table)
    print("\n" + table)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--run", default="main", help="run name; raw outputs go to eval/runs/<run>/")
    p.add_argument("--only", nargs="*", help="request ids to run")
    p.add_argument("--limit", type=int, help="run only the first N requests")
    p.add_argument("--concurrency", type=int, default=2)
    p.add_argument("--mapper-model", default=MODEL)
    p.add_argument("--force", action="store_true", help="re-run requests that already have output")
    p.add_argument("--report-only", action="store_true", help="re-score stored runs, no API calls")
    return p.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(parse_args())))
