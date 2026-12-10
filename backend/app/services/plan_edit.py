"""Edit one city's finished plan. Pure: no I/O, no LLM.

An edit re-runs only the scheduler and the validator. Every place already in the plan keeps its
day (a hard constraint), so one drag cannot reshuffle the whole trip; what an edit adds are
more hard constraints (a new day, a position in the day, a pinned start time). Everything is
marked required, so the optimiser may not drop a stop to make room. If the result does not
fit, the edit is rejected, not saved, and we look for a fix the traveller can apply: drop the
lowest-priority stop of the crowded day, or move it to another day.
"""

from datetime import date, time
from typing import Literal

from pydantic import BaseModel, Field

from app.graph.state import ShortlistEntry
from app.models.geo import TravelMatrix
from app.models.place import HoursConfidence, OpeningHours
from app.planning import scheduler as sched
from app.planning.models import (
    STOPS_PER_DAY,
    DayPlan,
    Dropped,
    DropReason,
    Hotel,
    ItemConstraint,
    Pace,
    PlaceFacts,
    Severity,
    ShortlistItem,
    TripRequest,
    Violation,
    day_window_for,
)
from app.planning.validator import validate

EDIT_TIME_LIMIT_S = 3  # the solver always uses its whole limit, so this is the edit latency
PROBE_TIME_LIMIT_S = 1  # for each "would this fix it?" trial
MAX_REMOVE_PROBES = 3
MAX_MOVE_PROBES = 3


class PlaceSnap(BaseModel):
    lat: float
    lon: float
    matrix_index: int | None = None  # row in the matrix; needed to add a place later
    opening_hours: OpeningHours | None = None
    hours_confidence: HoursConfidence = HoursConfidence.UNKNOWN


class PlanSnapshot(BaseModel):
    """What the planner knew about one city, kept so an edit can re-schedule without the
    network: opening hours and the travel matrix (hotel at row 0, shortlist in entry order)."""

    hotel: Hotel
    hotel_lat: float
    hotel_lon: float
    pace: Pace
    budget: float | None = None
    day_windows: dict[date, tuple[time, time]] = Field(default_factory=dict)
    places: dict[str, PlaceSnap]
    matrix: TravelMatrix


class EditError(ValueError):
    """The edit itself is wrong (unknown place, day outside the city): nothing to solve."""


class LegOp(BaseModel):
    """One operation, resolved to calendar dates."""

    kind: Literal["move", "remove", "pin", "unpin", "add"]
    place_id: str
    day: date | None = None
    position: int | None = None
    at: time | None = None


class Problem(BaseModel):
    place_id: str
    name: str
    day: date | None = None
    message: str


class Fix(BaseModel):
    kind: Literal["remove", "move"]
    place_id: str
    day: date | None = None  # the target day of a move
    message: str


class LegEdit(BaseModel):
    ok: bool
    days: list[DayPlan]
    shortlist: list[ShortlistEntry]
    dropped: list[Dropped]
    violations: list[Violation]
    pins: dict[str, time]
    problems: list[Problem] = Field(default_factory=list)
    fixes: list[Fix] = Field(default_factory=list)


def _key(v: Violation) -> tuple:
    return (v.code, v.item, v.day)


def _facts(snapshot: PlanSnapshot, entries: list[ShortlistEntry]) -> dict[str, PlaceFacts]:
    return {
        e.place_id: PlaceFacts(
            id=e.place_id,
            name=e.name,
            matrix_index=e.matrix_index or 0,
            opening_hours=snapshot.places[e.place_id].opening_hours,
            hours_confidence=snapshot.places[e.place_id].hours_confidence,
            estimated_cost=e.est_cost,
        )
        for e in entries
    }


def validate_plan(
    snapshot: PlanSnapshot, entries: list[ShortlistEntry], plan: list[DayPlan]
) -> list[Violation]:
    return validate(
        plan, request_for(snapshot, entries), _facts(snapshot, entries), snapshot.matrix
    )


def request_for(snapshot: PlanSnapshot, entries: list[ShortlistEntry]) -> TripRequest:
    return TripRequest(
        hotel=snapshot.hotel,
        pace=snapshot.pace,
        budget=snapshot.budget,
        must_do_ids=[e.place_id for e in entries if e.must_do],
    )


def _nice(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b}"


def _clock(t: time) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


class _Attempt(BaseModel):
    plan: list[DayPlan]
    dropped: list[Dropped]
    violations: list[Violation]


def _attempt(
    snapshot: PlanSnapshot,
    entries: list[ShortlistEntry],
    placed: set[str],
    dates: list[date],
    constraints: dict[str, ItemConstraint],
    limit_s: int,
) -> _Attempt:
    items = [
        ShortlistItem(
            place_id=e.place_id,
            matrix_index=e.matrix_index or 0,
            duration_min=e.duration_min,
            priority=e.priority,
            must_do=e.must_do,
            opening_hours=snapshot.places[e.place_id].opening_hours,
            hours_confidence=snapshot.places[e.place_id].hours_confidence,
        )
        for e in entries
        if e.place_id in placed
    ]
    plan, dropped = sched.schedule(
        items,
        dates,
        snapshot.hotel,
        snapshot.matrix,
        day_window=day_window_for(snapshot.pace),
        time_limit_seconds=limit_s,
        max_stops_per_day=STOPS_PER_DAY[snapshot.pace][1],
        day_windows=snapshot.day_windows or None,
        constraints=constraints,
    )
    return _Attempt(plan=plan, dropped=dropped, violations=validate_plan(snapshot, entries, plan))


def _works(attempt: _Attempt, baseline: set[tuple]) -> bool:
    """No stop was dropped and no error that the plan did not already have."""
    new_errors = [
        v for v in attempt.violations if v.severity == Severity.ERROR and _key(v) not in baseline
    ]
    return not attempt.dropped and not new_errors


def edit_leg(
    snapshot: PlanSnapshot,
    days: list[DayPlan],
    shortlist: list[ShortlistEntry],
    dropped: list[Dropped],
    pins: dict[str, time],
    ops: list[LegOp],
    *,
    time_limit_s: int = EDIT_TIME_LIMIT_S,
    probe_limit_s: int = PROBE_TIME_LIMIT_S,
) -> LegEdit:
    """Apply `ops` to one city's plan, or explain why they do not fit."""
    dates = [d.date for d in days]
    day_of = {s.place_id: d.date for d in days for s in d.stops}
    by_id = {e.place_id: e for e in shortlist}

    pins = dict(pins)
    # A place being added has no day yet; it is "placed" on the day the edit asks for.
    for op in ops:
        if op.kind == "add":
            if op.place_id in day_of:
                raise EditError(f"{by_id[op.place_id].name} is already in the plan")
            if op.place_id not in by_id or op.day not in dates:
                raise EditError("that place cannot be added on that day")
            day_of[op.place_id] = op.day
    removed: set[str] = set()
    changes: dict[str, ItemConstraint] = {}
    edited: set[str] = set()
    for op in ops:
        if op.place_id not in day_of or op.place_id in removed:
            raise EditError(f"{op.place_id} is not a scheduled stop in this plan")
        edited.add(op.place_id)
        if op.kind == "remove":
            removed.add(op.place_id)
            pins.pop(op.place_id, None)
            continue
        if op.day is not None and op.day not in dates:
            raise EditError(f"{_nice(op.day)} is not one of this city's days")
        limit = changes.setdefault(op.place_id, ItemConstraint())
        if op.kind in ("move", "add"):
            # A position past the end of the day means "last".
            others = sum(1 for p, d in day_of.items() if d == op.day and p != op.place_id)
            limit.day = op.day
            limit.position = min(op.position, others + 1) if op.position else None
        elif op.kind == "pin":
            pins[op.place_id] = op.at  # type: ignore[assignment]
            if op.day is not None:
                limit.day = op.day
        else:
            pins.pop(op.place_id, None)

    kept = [e for e in shortlist if e.place_id not in removed]
    placed = set(day_of) - removed

    def build(drop: frozenset[str] = frozenset(), move: tuple[str, date] | None = None):
        out: dict[str, ItemConstraint] = {}
        for pid in placed - drop:
            limit = changes.get(pid, ItemConstraint())
            out[pid] = ItemConstraint(
                day=limit.day or day_of[pid],
                start=pins.get(pid),
                position=limit.position,
                required=True,
            )
        if move is not None:
            pid, target = move
            out[pid] = ItemConstraint(day=target, start=None, required=True)
        return out

    added = {op.place_id for op in ops if op.kind == "add"}
    old_entries = [e for e in shortlist if e.place_id not in added]
    baseline = {
        _key(v) for v in validate_plan(snapshot, old_entries, days) if v.severity == Severity.ERROR
    }
    constraints = build()
    attempt = _attempt(snapshot, kept, placed, dates, constraints, time_limit_s)
    new_dropped = [d for d in dropped if d.place_id not in removed | added] + [
        Dropped(place_id=pid, must_do=by_id[pid].must_do, reason=DropReason.REMOVED)
        for pid in sorted(removed)
    ]
    if _works(attempt, baseline):
        return LegEdit(
            ok=True,
            days=attempt.plan,
            shortlist=kept,
            dropped=new_dropped,
            violations=attempt.violations,
            pins=pins,
        )

    problems = _problems(attempt, baseline, constraints, by_id, pins)
    fixes = _fixes(
        snapshot, kept, placed, dates, build, constraints, attempt, edited, baseline, probe_limit_s
    )
    return LegEdit(
        ok=False,
        days=days,
        shortlist=shortlist,
        dropped=dropped,
        violations=attempt.violations,
        pins=pins,
        problems=problems,
        fixes=fixes,
    )


def _problems(attempt, baseline, constraints, by_id, pins) -> list[Problem]:
    out: list[Problem] = []
    crowded: set[date] = set()
    for d in attempt.dropped:
        name = by_id[d.place_id].name
        limit = constraints.get(d.place_id)
        day = limit.day if limit else None
        if d.reason == DropReason.CLOSED_ALL_DAYS:
            when = f"on {_nice(day)}" if day else "on any day"
            if d.place_id in pins:
                when += f" at {_clock(pins[d.place_id])}"
            out.append(
                Problem(
                    place_id=d.place_id, name=name, day=day, message=f"{name} is closed {when}."
                )
            )
        else:
            if day:
                crowded.add(day)
            out.append(
                Problem(
                    place_id=d.place_id,
                    name=name,
                    day=day,
                    message=(
                        f"There is no room for {name} on {_nice(day) if day else 'that day'}: "
                        "opening hours, travel time and the daily stop limit leave no gap."
                    ),
                )
            )
    return out


def _fixes(
    snapshot, kept, placed, dates, build, constraints, attempt, edited, baseline, probe_limit_s
) -> list[Fix]:
    """Try the cheapest ways out and keep the ones that really work: drop the lowest-priority
    stop of the crowded day, or move it to another day."""
    by_id = {e.place_id: e for e in kept}
    days_in_trouble: list[date] = []
    for d in attempt.dropped:
        limit = constraints.get(d.place_id)
        if limit and limit.day and limit.day not in days_in_trouble:
            days_in_trouble.append(limit.day)
    if not days_in_trouble:
        return []

    # Never suggest dropping what the traveller just asked for or a must-do.
    candidates = sorted(
        (
            pid
            for pid, limit in constraints.items()
            if limit.day in days_in_trouble and pid not in edited and not by_id[pid].must_do
        ),
        key=lambda pid: (by_id[pid].priority, -by_id[pid].duration_min, pid),
    )
    fixes: list[Fix] = []

    for pid in candidates[:MAX_REMOVE_PROBES]:
        trial = _attempt(
            snapshot, kept, placed - {pid}, dates, build(drop=frozenset({pid})), probe_limit_s
        )
        if _works(trial, baseline):
            fixes.append(
                Fix(
                    kind="remove",
                    place_id=pid,
                    message=(
                        f"Remove {by_id[pid].name} (priority {by_id[pid].priority}, the lowest "
                        "on that day) and everything else fits."
                    ),
                )
            )
            break

    if candidates:
        pid = candidates[0]
        tried = 0
        for target in dates:
            if target in days_in_trouble or tried >= MAX_MOVE_PROBES:
                continue
            tried += 1
            trial = _attempt(
                snapshot, kept, placed, dates, build(move=(pid, target)), probe_limit_s
            )
            if _works(trial, baseline):
                fixes.append(
                    Fix(
                        kind="move",
                        place_id=pid,
                        day=target,
                        message=f"Move {by_id[pid].name} to {_nice(target)} instead.",
                    )
                )
                break
    return fixes
