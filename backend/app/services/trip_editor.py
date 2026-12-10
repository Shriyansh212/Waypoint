"""Edit a stored trip: apply operations, re-schedule and re-validate (no LLM), keep history.

Flow of `edit`: load the trip with its planning snapshot -> resolve each operation to the city
(leg) that owns the place -> `plan_edit.edit_leg` per affected city on a worker thread (the
solver is CPU-bound) -> if any city cannot take the edit, return the problems and fixes and
save nothing -> otherwise refresh road geometry for days whose route changed, rebuild the
result and store it together with the state it replaced (versions[]).
"""

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings
from app.graph import default_tools
from app.graph.failures import short_reason
from app.graph.nodes import PROFILE
from app.graph.state import ShortlistEntry
from app.models.edit import (
    AddOp,
    EditOp,
    EditProblem,
    EditRejection,
    MoveOp,
    PinOp,
    RemoveOp,
    SuggestedFix,
    VersionInfo,
)
from app.models.geo import LatLon, RouteGeometry, TravelMatrix
from app.models.place import Place
from app.models.trip import ChecksSummary, PlaceSummary, TripResult
from app.planning.models import DayPlan, Severity, Violation
from app.planning.validator import count_checks
from app.services import plan_edit
from app.services.plan_edit import LegEdit, LegOp, PlaceSnap, PlanSnapshot
from app.services.trip_result import merge_legs
from app.store import cache, trips
from app.tools._http import ToolError

logger = logging.getLogger("waypoint.edit")

RouteFn = Callable[[list[LatLon]], Awaitable[RouteGeometry]]
MatrixFn = Callable[[list[LatLon]], Awaitable[TravelMatrix]]


class EditUnavailable(Exception):
    """The trip cannot be edited right now (HTTP 409)."""


class EditInvalid(Exception):
    """The operations themselves are wrong (HTTP 422)."""


class EditConflict(Exception):
    """The trip changed while the edit was being worked out (HTTP 409); retry."""


class EditRefused(Exception):
    """The edit does not fit. Carries the body to send back; nothing was saved."""

    def __init__(self, rejection: EditRejection) -> None:
        super().__init__(rejection.detail)
        self.rejection = rejection


def _hhmm(t: time) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


@dataclass
class Prepared:
    """An edit worked out but not yet saved."""

    doc: dict[str, Any]
    before: TripResult
    merged: TripResult
    fields: dict[str, Any]
    label: str
    start: date


class Preview(BaseModel):
    """What an edit would change, in the planner's own numbers."""

    changes: list[str]  # the days whose stops or times differ, as they would be
    checks_passed: int
    checks_total: int
    errors: list[str]
    warnings: list[str]


class TripEditor:
    def __init__(
        self,
        db: AsyncDatabase,
        route_fn: RouteFn | None = None,
        time_limit_s: int = plan_edit.EDIT_TIME_LIMIT_S,
        probe_limit_s: int = plan_edit.PROBE_TIME_LIMIT_S,
        matrix_fn: MatrixFn | None = None,
    ) -> None:
        self._db = db
        self._route = route_fn
        self._matrix = matrix_fn
        self._time_limit = time_limit_s
        self._probe_limit = probe_limit_s

    # ---- loading ------------------------------------------------------------------------

    async def _load(self, trip_id: str) -> dict[str, Any]:
        doc = await trips.get_trip(self._db, trip_id, full=True)
        if doc is None:
            raise LookupError("trip not found")
        if doc["status"] not in ("complete", "needs_user_input") or not doc.get("result"):
            raise EditUnavailable("Only a finished plan can be edited.")
        return doc

    @staticmethod
    def _legs(doc: dict[str, Any]) -> tuple[TripResult, list[TripResult], list[PlanSnapshot]]:
        data = doc.get("plan_data")
        if not data:
            raise EditUnavailable(
                "This trip was planned before editing was available. Plan it again to edit it."
            )
        result = TripResult.model_validate(doc["result"])
        legs = result.legs or [result]
        snaps = [PlanSnapshot.model_validate(x) for x in data["legs"]]
        if len(snaps) != len(legs):
            raise EditUnavailable("This trip's saved plan data is out of date; plan it again.")
        return result, legs, snaps

    # ---- edit ---------------------------------------------------------------------------

    async def edit(self, trip_id: str, ops: list[EditOp]) -> None:
        """Apply `ops`. Raises EditRefused / EditInvalid / EditUnavailable / EditConflict."""
        prepared = await self._prepare(trip_id, ops)
        await self._store(prepared.doc, prepared.fields, prepared.label)

    async def inspect(self, trip_id: str):
        """(doc, result, legs, snapshots) of a trip that can be edited."""
        doc = await self._load(trip_id)
        return (doc, *self._legs(doc))

    async def plan(self, trip_id: str, ops: list[EditOp]) -> Prepared:
        """Work out an edit without saving it; the weather check inspects the plan it would give."""
        return await self._prepare(trip_id, ops)

    def describe(self, prepared: Prepared) -> Preview:
        return self._describe(prepared)

    async def preview(self, trip_id: str, ops: list[EditOp]) -> Preview:
        """What `edit` would do, without saving anything. Raises what `edit` would raise, so a
        preview that succeeds is a promise the same operations can be applied (unless the plan
        changes in between, which `edit` then reports as a conflict)."""
        prepared = await self._prepare(trip_id, ops)
        return self._describe(prepared)

    async def _prepare(self, trip_id: str, ops: list[EditOp]) -> Prepared:
        doc = await self._load(trip_id)
        result, loaded_legs, loaded_snaps = self._legs(doc)
        legs, snaps = list(loaded_legs), list(loaded_snaps)
        start = date.fromisoformat(str(doc["request"]["start_date"]))
        pins = {k: time.fromisoformat(v) for k, v in (doc.get("pins") or {}).items()}

        def day_number(d: date) -> int:
            return (d - start).days + 1

        per_leg: dict[int, list[LegOp]] = {}
        for op in ops:
            if isinstance(op, AddOp):
                index = await self._add(op, legs, snaps, start)
            else:
                index = next(
                    (
                        i
                        for i, leg in enumerate(legs)
                        if any(s.place_id == op.place_id for d in leg.days for s in d.stops)
                    ),
                    None,
                )
            if index is None:
                raise EditInvalid(f"{op.place_id} is not a scheduled stop in this trip")
            per_leg.setdefault(index, []).append(self._resolve(op, start))

        outcomes: dict[int, LegEdit] = {}
        for index, leg_ops in per_leg.items():
            leg, snap = legs[index], snaps[index]
            try:
                outcomes[index] = await asyncio.to_thread(
                    plan_edit.edit_leg,
                    snap,
                    leg.days,
                    leg.shortlist,
                    leg.dropped,
                    {p: t for p, t in pins.items() if p in snap.places},
                    leg_ops,
                    time_limit_s=self._time_limit,
                    probe_limit_s=self._probe_limit,
                )
            except plan_edit.EditError as exc:
                raise EditInvalid(str(exc)) from exc

        refused = [o for o in outcomes.values() if not o.ok]
        if refused:
            raise EditRefused(self._rejection(refused, legs, day_number))

        new_legs = list(legs)
        for index, outcome in outcomes.items():
            new_legs[index] = await self._rebuilt(legs[index], snaps[index], outcome)
        # Pins of the cities that were edited are whatever those cities now hold; others stay.
        edited_ids = {pid for i in outcomes for pid in snaps[i].places}
        new_pins = {k: v for k, v in pins.items() if k not in edited_ids}
        for outcome in outcomes.values():
            new_pins.update(outcome.pins)

        if result.legs:
            data = doc["plan_data"]
            merged = merge_legs(
                new_legs,
                result.transfers,
                [Violation.model_validate(v) for v in data["transfer_violations"]],
                data["transfer_checks"],
            )
        else:
            merged = new_legs[0]

        status = doc["status"]
        if status == "needs_user_input" and merged.checks.failed == 0:
            status = "complete"
        fields: dict[str, Any] = {
            "result": merged.model_dump(mode="json"),
            "pins": {k: _hhmm(v) for k, v in new_pins.items()},
            "status": status,
        }
        if snaps != loaded_snaps:  # a place was added: the matrix and places grew
            fields["plan_data"] = {
                **doc["plan_data"],
                "legs": [sn.model_dump(mode="json") for sn in snaps],
            }
        return Prepared(
            doc=doc,
            before=result,
            merged=merged,
            fields=fields,
            label=self._label(ops, legs, day_number),
            start=start,
        )

    # ---- adding a place -------------------------------------------------------------------

    async def _add(
        self, op: AddOp, legs: list[TripResult], snaps: list[PlanSnapshot], start: date
    ) -> int:
        """Bring a place we hold into the city it belongs to (nearest hotel among the cities
        that have that day), extending its travel matrix. Updates `legs` and `snaps`."""
        if any(s.place_id == op.place_id for leg in legs for d in leg.days for s in d.stops):
            raise EditInvalid("That place is already in the plan.")
        target = start + timedelta(days=op.day - 1)
        candidates = [i for i, leg in enumerate(legs) if any(d.date == target for d in leg.days)]
        if not candidates:
            raise EditInvalid(f"Day {op.day} is not one of this trip's days.")
        found = await cache.get_places(self._db, [op.place_id])
        if not found:
            raise EditInvalid("That place is unknown. Find it through the assistant first.")
        place = found[0]

        def gap(i: int) -> float:
            sn = snaps[i]
            return math.hypot(sn.hotel_lat - place.lat, sn.hotel_lon - place.lon)

        index = min(candidates, key=gap)
        leg, snap = legs[index], snaps[index]
        if place.id not in snap.places:
            snap = await self._extend(snap, place)
            snaps[index] = snap
        entries = leg.shortlist
        if not any(e.place_id == place.id for e in entries):
            entries = [
                *entries,
                ShortlistEntry(
                    place_id=place.id,
                    name=place.name,
                    duration_min=op.duration_min,
                    priority=3,
                    est_cost=0.0,
                    cost_source="category_default",
                    reason="Added by you",
                    must_do=False,
                    matrix_index=snap.places[place.id].matrix_index,
                ),
            ]
        summaries = leg.places
        if not any(p.id == place.id for p in summaries):
            summaries = [
                *summaries,
                PlaceSummary(
                    id=place.id,
                    name=place.name,
                    lat=place.lat,
                    lon=place.lon,
                    address=place.address,
                    categories=place.categories,
                    website=place.website,
                    hours_confidence=place.hours_confidence,
                    opening_hours=place.opening_hours,
                    opening_hours_raw=place.opening_hours_raw,
                ),
            ]
        legs[index] = leg.model_copy(update={"shortlist": entries, "places": summaries})
        return index

    async def _extend(self, snap: PlanSnapshot, place: Place) -> PlanSnapshot:
        """One more row and column in the travel matrix, for `place`. Only the new place's
        times are fetched; the old rows are kept as they were (rows of places that are no
        longer known stay empty for the new place, and nothing in the plan uses them)."""
        if self._matrix is None:
            raise EditUnavailable("Adding places is not available right now.")
        old = snap.matrix
        size = len(old.minutes)
        known = sorted(
            (p.matrix_index, pid) for pid, p in snap.places.items() if p.matrix_index is not None
        )
        rows = [0, *(i for i, _ in known)]
        points = [
            LatLon(lat=snap.hotel_lat, lon=snap.hotel_lon),
            *(LatLon(lat=snap.places[pid].lat, lon=snap.places[pid].lon) for _, pid in known),
            LatLon(lat=place.lat, lon=place.lon),
        ]
        try:
            fresh = await self._matrix(points)
        except ToolError as exc:
            raise EditUnavailable(
                f"Travel times are unavailable right now ({short_reason(exc)}). "
                "Please try again in a few minutes."
            ) from exc

        def grow(grid: list[list[float | None]], new: list[list[float | None]]):
            out = [[*row, None] for row in grid] + [[None] * (size + 1)]
            last = len(points) - 1
            for pos, i in enumerate(rows):
                out[i][size] = new[pos][last]
                out[size][i] = new[last][pos]
            out[size][size] = 0.0
            return out

        matrix = old.model_copy(
            update={
                "minutes": grow(old.minutes, fresh.minutes),
                "distance_m": grow(old.distance_m, fresh.distance_m),
            }
        )
        places = {
            **snap.places,
            place.id: PlaceSnap(
                lat=place.lat,
                lon=place.lon,
                matrix_index=size,
                opening_hours=place.opening_hours,
                hours_confidence=place.hours_confidence,
            ),
        }
        return snap.model_copy(update={"matrix": matrix, "places": places})

    def _describe(self, p: Prepared) -> Preview:
        names = {
            e.place_id: e.name
            for result in (p.before, p.merged)
            for leg in (result.legs or [result])
            for e in leg.shortlist
        }

        def sig(day) -> list[tuple[str, str]]:
            return [(s.place_id, str(s.start)) for s in day.stops]

        changes = []
        for before, after in zip(p.before.days, p.merged.days, strict=True):
            if sig(before) == sig(after):
                continue
            n = (after.date - p.start).days + 1
            stops = ", ".join(
                f"{str(s.start)[:5]} {names.get(s.place_id, s.place_id)}" for s in after.stops
            )
            changes.append(f"Day {n} ({after.date:%a %d %b}): {stops or 'no stops'}")
        checks = p.merged.checks
        return Preview(
            changes=changes,
            checks_passed=checks.passed,
            checks_total=checks.total,
            errors=[v.message for v in checks.items if v.severity == Severity.ERROR],
            warnings=[v.message for v in checks.items if v.severity != Severity.ERROR],
        )

    @staticmethod
    def _resolve(op: EditOp, start: date) -> LegOp:
        def date_of(n: int) -> date:
            return start + timedelta(days=n - 1)

        if isinstance(op, MoveOp):
            return LegOp(
                kind="move", place_id=op.place_id, day=date_of(op.day), position=op.position
            )
        if isinstance(op, AddOp):
            return LegOp(
                kind="add", place_id=op.place_id, day=date_of(op.day), position=op.position
            )
        if isinstance(op, RemoveOp):
            return LegOp(kind="remove", place_id=op.place_id)
        assert isinstance(op, PinOp)
        if op.time is None:
            return LegOp(kind="unpin", place_id=op.place_id)
        return LegOp(
            kind="pin",
            place_id=op.place_id,
            at=op.time.replace(second=0, microsecond=0),
            day=date_of(op.day) if op.day else None,
        )

    @staticmethod
    def _label(ops: list[EditOp], legs: list[TripResult], day_number) -> str:
        names = {e.place_id: e.name for leg in legs for e in leg.shortlist}
        parts = []
        for op in ops:
            name = names.get(op.place_id, op.place_id)
            if isinstance(op, MoveOp):
                parts.append(f"Moved {name} to day {op.day}")
            elif isinstance(op, AddOp):
                parts.append(f"Added {name} to day {op.day}")
            elif isinstance(op, RemoveOp):
                parts.append(f"Removed {name}")
            elif op.time is None:
                parts.append(f"Unpinned {name}")
            else:
                parts.append(f"Pinned {name} to {_hhmm(op.time)}")
        return "; ".join(parts)

    def _rejection(self, refused: list[LegEdit], legs, day_number) -> EditRejection:
        problems = [
            EditProblem(
                place_id=p.place_id,
                name=p.name,
                day=day_number(p.day) if p.day else None,
                message=p.message,
            )
            for o in refused
            for p in o.problems
        ]
        suggestions = []
        for o in refused:
            for f in o.fixes:
                operation: EditOp = (
                    RemoveOp(op="remove", place_id=f.place_id)
                    if f.kind == "remove"
                    else MoveOp(op="move", place_id=f.place_id, day=day_number(f.day))  # type: ignore[arg-type]
                )
                suggestions.append(SuggestedFix(message=f.message, operation=operation))
        violations = [v for o in refused for v in o.violations if v.severity == Severity.ERROR]
        detail = problems[0].message if problems else "That change breaks the plan's rules."
        return EditRejection(
            detail=detail, problems=problems, violations=violations, suggestions=suggestions
        )

    async def _rebuilt(self, leg: TripResult, snap: PlanSnapshot, outcome: LegEdit) -> TripResult:
        days = await self._with_routes(leg.days, outcome.days, snap)
        errors = sum(v.severity == Severity.ERROR for v in outcome.violations)
        total = count_checks(days, plan_edit.request_for(snap, outcome.shortlist))
        scheduled = {s.place_id for d in days for s in d.stops}
        cost = sum(e.est_cost for e in outcome.shortlist if e.place_id in scheduled)
        return leg.model_copy(
            update={
                "days": days,
                "shortlist": outcome.shortlist,
                "dropped": outcome.dropped,
                "estimated_cost_usd": round(cost, 2),
                "checks": ChecksSummary(
                    total=total,
                    passed=max(total - errors, 0),
                    failed=errors,
                    warnings=len(outcome.violations) - errors,
                    items=outcome.violations,
                ),
            }
        )

    async def _with_routes(
        self, old: list[DayPlan], new: list[DayPlan], snap: PlanSnapshot
    ) -> list[DayPlan]:
        """Keep the road line of a day whose stops did not change; fetch the others."""
        before = {d.date: d for d in old}

        async def fill(day: DayPlan) -> DayPlan:
            previous = before.get(day.date)
            same = previous and [s.place_id for s in previous.stops] == [
                s.place_id for s in day.stops
            ]
            if same:
                return day.model_copy(update={"route": previous.route})
            if not day.stops or self._route is None:
                return day.model_copy(update={"route": None})
            hotel = LatLon(lat=snap.hotel_lat, lon=snap.hotel_lon)
            stops = [
                LatLon(lat=snap.places[s.place_id].lat, lon=snap.places[s.place_id].lon)
                for s in day.stops
            ]
            try:
                route = await self._route([hotel, *stops, hotel])
            except ToolError as exc:
                logger.warning("route for %s failed after an edit: %s", day.date, exc)
                return day.model_copy(update={"route": None})
            return day.model_copy(update={"route": route})

        return list(await asyncio.gather(*(fill(d) for d in new)))

    # ---- history ------------------------------------------------------------------------

    async def _store(self, doc: dict[str, Any], fields: dict[str, Any], label: str) -> None:
        now = datetime.now(UTC)
        previous = {
            "label": label,
            "at": now,
            "result": doc["result"],
            "pins": doc.get("pins") or {},
            "status": doc["status"],
        }
        ok = await trips.save_edit(
            self._db,
            doc["_id"],
            doc.get("rev", 0),
            fields,
            previous,
            doc.get("version_count", 0),
            now,
        )
        if not ok:
            raise EditConflict("The plan changed while this edit was being checked. Try again.")

    async def undo(self, trip_id: str) -> None:
        doc = await trips.get_trip(self._db, trip_id, full=True)
        if doc is None:
            raise LookupError("trip not found")
        if not doc.get("plan_data"):
            raise EditUnavailable("This trip has no edit history.")
        versions = doc.get("versions") or []
        if not versions:
            raise EditUnavailable("There is nothing to undo.")
        last = versions[-1]
        ok = await trips.save_undo(
            self._db,
            trip_id,
            doc.get("rev", 0),
            {"result": last["result"], "pins": last["pins"], "status": last["status"]},
            len(versions),
            datetime.now(UTC),
        )
        if not ok:
            raise EditConflict("The plan changed while undoing. Try again.")

    async def versions(self, trip_id: str) -> list[VersionInfo]:
        doc = await trips.get_trip(self._db, trip_id, full=True)
        if doc is None:
            raise LookupError("trip not found")
        return [
            VersionInfo(n=i, label=v["label"], at=v["at"])
            for i, v in enumerate(doc.get("versions") or [], start=1)
        ]


def default_editor(db: AsyncDatabase, settings: Settings) -> TripEditor:
    """The editor wired to OpenRouteService for the road lines of changed days."""
    tools = default_tools(db, settings=settings)

    async def route(points: list[LatLon]) -> RouteGeometry:
        return await tools.route_geometry(points, PROFILE)

    async def matrix(points: list[LatLon]) -> TravelMatrix:
        return await tools.travel_matrix(points, PROFILE)

    return TripEditor(db, route, matrix_fn=matrix)
