"""The graph's nodes, bound to injected dependencies.

Conventions:
- A node returns a partial state update. `status` is only set when the run must stop.
- Once status is not "running" every later node is a no-op, so a failure flows to the end
  of the graph without special wiring.
- ToolError (a failed provider call or LLM call) from a required node fails the run;
  research, climate, stay lodging search, routes and writing degrade with a warning instead.
"""

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from app.data.interests import INTEREST_CATEGORIES
from app.graph import guards, prompts
from app.graph.deps import GraphDeps
from app.graph.failures import describe_failure, short_reason
from app.graph.schemas import BriefDraft, PickDraft, Preferences, WriterDraft
from app.graph.state import AttemptPick, AttemptRecord, ProgressEvent, TripState
from app.graph.stay import build_stay, centroid
from app.models.geo import LatLon, Profile
from app.planner.llm import current_node
from app.planning import scheduler as sched
from app.planning.models import (
    STOPS_PER_DAY,
    DayPlan,
    Dropped,
    Hotel,
    Pace,
    PlaceFacts,
    ShortlistItem,
    TripRequest,
    Violation,
    day_window_for,
)
from app.planning.validator import count_checks, has_errors, validate
from app.services.group_filter import filter_candidates
from app.tools._http import NotFoundError, ToolError
from app.tools.wikivoyage import MAX_SECTION_CHARS, rank_sections

logger = logging.getLogger("waypoint.graph")

HAIKU = "claude-haiku-5-5"  # cheap steps: parsing, summarising
SONNET = "claude-sonnet-5-5"  # picking and writing
PROFILE: Profile = "driving-car"
MAX_PICK_ATTEMPTS = 3  # the first pick plus at most two retries
MAX_DROP_PASSES = 3
DEFAULT_INTERESTS = ["history", "food"]
RESEARCH_SECTIONS = 6

NodeFn = Callable[["Nodes", TripState], Awaitable[dict[str, Any]]]


def _ev(node: str, message: str, status: str = "done") -> ProgressEvent:
    return ProgressEvent(node=node, status=status, message=message)  # type: ignore[arg-type]


START_MESSAGES = {
    "parse_request": "Reading your request",
    "research": "Reading Wikivoyage",
    "find_places": "Searching for places",
    "climate": "Checking typical weather",
    "pick_places": "Choosing places",
    "choose_stay": "Choosing where to stay",
    "schedule": "Scheduling the days",
    "validate": "Checking the plan",
    "drop_and_continue": "Removing what does not fit",
    "add_routes": "Fetching road routes",
    "write": "Writing the trip copy",
}


def _start_message(name: str, state: TripState) -> str:
    if name == "pick_places" and state.attempts:
        return f"Choosing places (attempt {state.attempts + 1})"
    return START_MESSAGES[name]


def node(name: str) -> Callable[[NodeFn], NodeFn]:
    """Wrap a node: skip when the run already stopped, announce start and finish, attribute
    LLM usage to the node, and turn a ToolError into a failed run."""

    def decorate(fn: NodeFn) -> NodeFn:
        @functools.wraps(fn)
        async def wrapper(self: "Nodes", state: TripState) -> dict[str, Any]:
            if state.status != "running":
                return {}
            token = current_node.set(name)
            try:
                await self._emit(name, "start", _start_message(name, state))
                try:
                    update = await fn(self, state)
                except ToolError as exc:
                    logger.warning("node %s failed: %s", name, exc)
                    update = {
                        "status": "failed",
                        "progress": [_ev(name, describe_failure(exc), "error")],
                    }
                for event in update.get("progress", []):
                    await self._emit(name, event.status, event.message)
                return update
            finally:
                current_node.reset(token)

        return wrapper

    return decorate


def _short_name(destination: str) -> str:
    return destination.split(",")[0].strip()


def _attempt_record(
    attempt: int, stage: str, entries, dropped: list[Dropped], violations: list[Violation]
) -> AttemptRecord:
    return AttemptRecord(
        attempt=attempt,
        stage=stage,  # type: ignore[arg-type]
        picked=[
            AttemptPick(
                place_id=e.place_id,
                name=e.name,
                priority=e.priority,
                duration_min=e.duration_min,
                est_cost=e.est_cost,
                must_do=e.must_do,
            )
            for e in entries
        ],
        unscheduled=dropped,
        violations=violations,
    )


def trip_request_for(state: TripState, entries) -> TripRequest:
    """The validator's view of the trip: hotel, pace, budget and must-do ids."""
    req, stay = state.request, state.stay
    assert stay and req.pace
    return TripRequest(
        hotel=Hotel(id=stay.hotel.id, name=stay.hotel.name, matrix_index=0),
        pace=req.pace,
        budget=req.budget,
        must_do_ids=[e.place_id for e in entries if e.must_do],
    )


class Nodes:
    def __init__(self, deps: GraphDeps) -> None:
        self.llm = deps.llm
        self.tools = deps.tools
        self.time_limit = deps.schedule_time_limit_s
        self._emit_hook = deps.emit

    async def _emit(self, node: str, phase: str, message: str) -> None:
        if self._emit_hook is None:
            return
        try:
            await self._emit_hook(node, phase, message)
        except Exception:  # noqa: BLE001 - a broken event sink must not fail the trip
            logger.exception("emitting progress for %s failed", node)

    # ---- parse_request -----------------------------------------------------

    @node("parse_request")
    async def parse_request(self, state: TripState) -> dict[str, Any]:
        req = state.request
        events: list[ProgressEvent] = []
        update: dict[str, Any] = {}

        wants_llm = bool(req.free_text) and (
            not req.destination
            or not req.interests
            or req.pace is None
            or req.budget is None
            or not req.must_do
        )
        if wants_llm:
            # The model only turns free text into the same structured fields the form has.
            # It fills gaps; anything the traveller set explicitly wins.
            prefs = await self.llm.generate_structured(
                prompts.parse_request_prompt(req), Preferences, model=HAIKU
            )
            if not req.destination and prefs.destination and prefs.destination.strip():
                update["destination"] = prefs.destination.strip()
            if not req.interests:
                update["interests"] = [i for i in prefs.interests if i in INTEREST_CATEGORIES]
            if req.pace is None and prefs.pace:
                update["pace"] = Pace(prefs.pace)
            if req.budget is None and prefs.budget_usd and prefs.budget_usd > 0:
                update["budget"] = prefs.budget_usd
            if not req.must_do:
                update["must_do"] = [n.strip() for n in prefs.must_do if n.strip()][:10]
            if "travellers" not in req.model_fields_set and prefs.travellers:
                update["travellers"] = min(max(prefs.travellers, 1), 20)
            events.append(_ev("parse_request", "Read preferences from the free-text message."))

        merged = req.model_copy(update=update)
        valid = [i for i in dict.fromkeys(merged.interests) if i in INTEREST_CATEGORIES]
        if len(valid) != len(merged.interests):
            events.append(_ev("parse_request", "Ignored interests we do not support.", "warning"))
        if not valid:
            valid = list(DEFAULT_INTERESTS)
            events.append(
                _ev("parse_request", f"No interests given; using {', '.join(valid)}.", "warning")
            )
        merged = merged.model_copy(
            update={"interests": valid, "pace": merged.pace or Pace.BALANCED}
        )

        missing = [
            label
            for label, value in (
                ("destination", merged.destination),
                ("start_date", merged.start_date),
                ("end_date", merged.end_date),
            )
            if not value
        ]
        if missing:
            events.append(_ev("parse_request", f"Need from you: {', '.join(missing)}.", "error"))
            return {"request": merged, "status": "needs_user_input", "progress": events}

        try:
            city = await self.tools.resolve_city(merged.destination or "")
        except NotFoundError:
            events.append(
                _ev("parse_request", f"Could not find {merged.destination!r} on the map.", "error")
            )
            return {"request": merged, "status": "needs_user_input", "progress": events}
        events.append(_ev("parse_request", f"Planning {merged.n_days} days in {city.name}."))
        return {"request": merged, "city": city, "progress": events}

    # ---- research, find_places, climate (run in parallel) ------------------

    @node("research")
    async def research(self, state: TripState) -> dict[str, Any]:
        req = state.request
        title = _short_name(req.destination or "")
        try:
            sections = await self.tools.wikivoyage(title)
            query = " ".join([*req.interests, *req.must_do, req.free_text or ""])
            ranked = rank_sections(sections, query, RESEARCH_SECTIONS) or sections[:3]
            numbered = [
                (f"s{i}", s.model_copy(update={"text": s.text[:MAX_SECTION_CHARS]}))
                for i, s in enumerate(ranked, start=1)
            ]
            draft = await self.llm.generate_structured(
                prompts.research_prompt(title, req, numbered), BriefDraft, model=HAIKU
            )
        except ToolError as exc:
            return {
                "progress": [
                    _ev("research", f"Skipped the local brief: {short_reason(exc)}", "warning")
                ]
            }
        brief = guards.build_brief(draft, numbered)
        return {
            "brief": brief,
            "progress": [
                _ev("research", f"Wrote a brief from {len(numbered)} Wikivoyage sections.")
            ],
        }

    @node("find_places")
    async def find_places(self, state: TripState) -> dict[str, Any]:
        req = state.request
        candidates = await self.tools.find_candidates(req.destination or "", req.interests)
        if not candidates.places:
            return {
                "status": "failed",
                "progress": [_ev("find_places", "No places found for these interests.", "error")],
            }
        message = f"Found {len(candidates.places)} places"
        return {"candidates": candidates, "progress": [_ev("find_places", message)]}

    @node("climate")
    async def climate(self, state: TripState) -> dict[str, Any]:
        assert state.city and state.request.start_date
        try:
            summary = await self.tools.climate(
                state.city.lat, state.city.lon, state.request.start_date.month
            )
        except ToolError as exc:
            return {
                "progress": [_ev("climate", f"No climate data: {short_reason(exc)}", "warning")]
            }
        return {"climate": summary, "progress": [_ev("climate", "Fetched typical weather.")]}

    # ---- pick_places -------------------------------------------------------

    @node("pick_places")
    async def pick_places(self, state: TripState) -> dict[str, Any]:
        req, cands = state.request, state.candidates
        assert cands and req.pace
        attempt = state.attempts + 1

        group = req.group
        places, by_interest, removed = cands.places, cands.by_interest, []
        if group and group.dealbreakers:
            # Hard filter: a place any member refuses never reaches the picker. A must-do that
            # someone else refused ends up unmatched, and says so below.
            places, by_interest, removed = filter_candidates(
                places, by_interest, group.dealbreakers
            )
        matches, unmatched = guards.resolve_must_dos(req.must_do, places)
        owners: dict[str, list[str]] = {}
        for item in group.must_dos if group else []:
            if item.name in matches:
                owners.setdefault(matches[item.name], []).extend(item.members)
        view = guards.candidate_view(places, by_interest, first=matches.values())
        stops_range = STOPS_PER_DAY[req.pace]
        max_total = min(stops_range[1] * req.n_days, guards.MAX_SHORTLIST)
        errors = [v for v in state.violations if v.severity == "error"]

        prompt = prompts.pick_prompt(
            req,
            _short_name(req.destination or ""),
            view,
            matches,
            unmatched,
            state.brief,
            state.climate,
            previous=state.shortlist if errors else [],
            violations=errors,
            stops_range=stops_range,
            dropped=state.dropped,
        )
        draft = await self.llm.generate_structured(prompt, PickDraft, model=SONNET)
        result = guards.accept_picks(
            draft,
            view,
            matches.values(),
            max_total,
            travellers=req.travellers,
            members=group.members if group else (),
            must_do_owners=owners,
        )

        events = [_ev("pick_places", f"Attempt {attempt}: picked {len(result.entries)} places.")]
        if result.rejected_ids:
            events.append(
                _ev(
                    "pick_places",
                    f"Rejected unknown ids: {', '.join(result.rejected_ids)}.",
                    "warning",
                )
            )
        if removed:
            events.append(
                _ev("pick_places", f"Left out {len(removed)} places that break a dealbreaker.")
            )
        if result.serves_filled:
            events.append(
                _ev(
                    "pick_places",
                    f"Chose the members for {len(result.serves_filled)} stops by interest.",
                    "warning",
                )
            )
        if result.forced_must_dos:
            events.append(_ev("pick_places", "Added must-dos the model left out.", "warning"))
        if result.trimmed:
            events.append(
                _ev("pick_places", f"Trimmed {len(result.trimmed)} to fit the pace.", "warning")
            )
        if unmatched:
            events.append(
                _ev("pick_places", f"No match for must-do: {', '.join(unmatched)}.", "warning")
            )
        if not result.entries:
            events.append(_ev("pick_places", "The picker returned no usable places.", "error"))
            return {"attempts": attempt, "status": "failed", "progress": events}
        return {
            "attempts": attempt,
            "shortlist": result.entries,
            "unmatched_must_dos": unmatched,
            "progress": events,
        }

    # ---- choose_stay -------------------------------------------------------

    @node("choose_stay")
    async def choose_stay(self, state: TripState) -> dict[str, Any]:
        req, cands, city = state.request, state.candidates, state.city
        assert cands and city and req.start_date and req.end_date
        by_id = {p.id: p for p in cands.places}
        centre = centroid([(by_id[e.place_id].lat, by_id[e.place_id].lon) for e in state.shortlist])
        events: list[ProgressEvent] = []
        if state.stay is not None:
            pool = state.stay.pool  # already searched on an earlier attempt
        else:
            try:
                pool = await self.tools.search_lodging(city.lat, city.lon)
            except ToolError as exc:
                pool = []
                events.append(
                    _ev("choose_stay", f"Lodging search failed: {short_reason(exc)}", "warning")
                )
        stay = build_stay(
            centre,
            pool,
            _short_name(req.destination or ""),
            req.start_date,
            req.end_date,
            req.travellers,
        )
        if stay.source == "centre_fallback":
            events.append(
                _ev("choose_stay", "No lodging found; routing from the centre.", "warning")
            )
        else:
            events.append(_ev("choose_stay", f"Stay area: {stay.hotel.name}."))
        return {"stay": stay, "progress": events}

    # ---- schedule ----------------------------------------------------------

    @node("schedule")
    async def schedule(self, state: TripState) -> dict[str, Any]:
        cands, stay = state.candidates, state.stay
        assert cands and stay
        by_id = {p.id: p for p in cands.places}
        entries = [
            e.model_copy(update={"matrix_index": i}) for i, e in enumerate(state.shortlist, 1)
        ]
        points = [LatLon(lat=stay.lat, lon=stay.lon)] + [
            LatLon(lat=by_id[e.place_id].lat, lon=by_id[e.place_id].lon) for e in entries
        ]
        matrix = await self.tools.travel_matrix(points, PROFILE)
        plan, dropped = await self._solve(entries, state, matrix)
        scheduled = sum(len(d.stops) for d in plan)
        days_used = sum(1 for d in plan if d.stops)
        events = [
            _ev("schedule", f"Scheduled {days_used} days ({scheduled} of {len(entries)} places)")
        ]
        return {
            "shortlist": entries,
            "matrix": matrix,
            "plan": plan,
            "dropped": dropped,
            "progress": events,
        }

    async def _solve(
        self, entries, state: TripState, matrix
    ) -> tuple[list[DayPlan], list[Dropped]]:
        req, stay = state.request, state.stay
        assert state.candidates and stay and req.start_date and req.pace
        by_id = {p.id: p for p in state.candidates.places}
        items = [
            ShortlistItem(
                place_id=e.place_id,
                matrix_index=e.matrix_index or 0,
                duration_min=e.duration_min,
                priority=e.priority,
                must_do=e.must_do,
                opening_hours=by_id[e.place_id].opening_hours,
                hours_confidence=by_id[e.place_id].hours_confidence,
            )
            for e in entries
        ]
        days = [req.start_date + timedelta(days=i) for i in range(req.n_days)]
        # OR-Tools is CPU-bound for up to its time limit; run it off the event loop.
        return await asyncio.to_thread(
            sched.schedule,
            items,
            days,
            stay.hotel,
            matrix,
            day_window=day_window_for(req.pace),
            time_limit_seconds=self.time_limit,
            max_stops_per_day=STOPS_PER_DAY[req.pace][1],
            day_windows=state.day_windows or None,
        )

    # ---- validate ----------------------------------------------------------

    def _check(self, state: TripState, entries, plan: list[DayPlan]) -> list[Violation]:
        req, stay = state.request, state.stay
        assert state.candidates and stay and state.matrix and req.pace
        by_id = {p.id: p for p in state.candidates.places}
        facts = {
            e.place_id: PlaceFacts(
                id=e.place_id,
                name=e.name,
                matrix_index=e.matrix_index or 0,
                opening_hours=by_id[e.place_id].opening_hours,
                hours_confidence=by_id[e.place_id].hours_confidence,
                estimated_cost=e.est_cost,
            )
            for e in entries
        }
        return validate(plan, trip_request_for(state, entries), facts, state.matrix)

    @node("validate")
    async def validate(self, state: TripState) -> dict[str, Any]:
        violations = self._check(state, state.shortlist, state.plan)
        errors = sum(v.severity == "error" for v in violations)
        warnings = len(violations) - errors
        total = count_checks(state.plan, trip_request_for(state, state.shortlist))
        passed = max(total - errors, 0)
        status = "warning" if errors else "done"
        message = f"{passed} checks passed" if not errors else f"{passed} of {total} checks passed"
        if errors:
            message += f", {errors} failed"
        if warnings:
            message += f", {warnings} warning{'s' if warnings != 1 else ''}"
        record = _attempt_record(
            state.attempts, "validate", state.shortlist, state.dropped, violations
        )
        events = [_ev("validate", message, status)]
        if errors and not guards.retry_can_help(
            violations, state.shortlist, state.dropped, state.request.budget
        ):
            events.append(
                _ev(
                    "validate",
                    "Picking again cannot fix this (a must-do alone breaks the budget or is "
                    "closed on every day), so skipping retries.",
                    "warning",
                )
            )
        return {"violations": violations, "history": [record], "progress": events}

    # ---- drop_and_continue -------------------------------------------------

    @node("drop_and_continue")
    async def drop_and_continue(self, state: TripState) -> dict[str, Any]:
        """Retries are used up. Remove what is breaking the plan and keep the rest."""
        assert state.matrix
        shortlist, plan, violations = list(state.shortlist), state.plan, state.violations
        dropped = state.dropped
        events: list[ProgressEvent] = []
        for _ in range(MAX_DROP_PASSES):
            if not has_errors(violations):
                break
            drops = guards.select_drops(violations, plan, shortlist, state.request.budget)
            if not drops:
                break
            names = [e.name for e in shortlist if e.place_id in drops]
            shortlist = [e for e in shortlist if e.place_id not in drops]
            events.append(_ev("drop_and_continue", f"Dropped: {', '.join(names)}.", "warning"))
            plan, dropped = await self._solve(shortlist, state, state.matrix)
            violations = self._check(state, shortlist, plan)
        if has_errors(violations):
            events.append(_ev("drop_and_continue", "Some problems could not be fixed.", "warning"))
        record = _attempt_record(state.attempts, "after_drops", shortlist, dropped, violations)
        return {
            "shortlist": shortlist,
            "plan": plan,
            "dropped": dropped,
            "violations": violations,
            "history": [record],
            "progress": events,
        }

    # ---- add_routes --------------------------------------------------------

    @node("add_routes")
    async def add_routes(self, state: TripState) -> dict[str, Any]:
        """Road geometry for each day, only once the plan passes validation."""
        if has_errors(state.violations):
            return {
                "progress": [
                    _ev("add_routes", "Skipped: the plan has unresolved errors.", "warning")
                ]
            }
        stay, by_id = state.stay, {p.id: p for p in state.candidates.places}  # type: ignore[union-attr]
        assert stay

        failures: list[str] = []

        async def route_for(day: DayPlan) -> DayPlan:
            if not day.stops:
                return day
            hotel = LatLon(lat=stay.lat, lon=stay.lon)
            stops = [
                LatLon(lat=by_id[s.place_id].lat, lon=by_id[s.place_id].lon) for s in day.stops
            ]
            try:
                route = await self.tools.route_geometry([hotel, *stops, hotel], PROFILE)
            except ToolError as exc:
                # A missing route only costs the map line, so the trip goes on, but say so.
                logger.warning("route_geometry failed for %s: %s", day.date.isoformat(), exc)
                failures.append(f"{day.date.isoformat()}: {short_reason(exc)}")
                return day
            return day.model_copy(update={"route": route})

        plan = list(await asyncio.gather(*(route_for(d) for d in state.plan)))
        found = sum(d.route is not None for d in plan)
        wanted = sum(bool(d.stops) for d in plan)
        status = "done" if found == wanted else "warning"
        events = [_ev("add_routes", f"Routes for {found} of {wanted} days.", status)]
        events += [_ev("add_routes", f"No route for {f}", "warning") for f in sorted(failures)]
        return {"plan": plan, "progress": events}

    # ---- write -------------------------------------------------------------

    @node("write")
    async def write(self, state: TripState) -> dict[str, Any]:
        req = state.request
        assert req.start_date
        final = "needs_user_input" if has_errors(state.violations) else "complete"
        try:
            draft = await self.llm.generate_structured(
                prompts.write_prompt(
                    _short_name(req.destination or ""),
                    state.plan,
                    state.shortlist,
                    state.climate,
                    req.start_date,
                ),
                WriterDraft,
                model=SONNET,
            )
        except ToolError as exc:
            return {
                "status": final,
                "progress": [_ev("write", f"No trip copy: {short_reason(exc)}", "warning")],
            }
        # Code merges the text by id. Places, order and times come only from the plan.
        texts = guards.merge_copy(draft, state.plan)
        return {"texts": texts, "status": final, "progress": [_ev("write", "Wrote the trip copy.")]}
