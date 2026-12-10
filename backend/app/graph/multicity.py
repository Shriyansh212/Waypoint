"""Multi-city trips: one single-city plan per leg, joined by travel days.

Each city is planned by the same graph as a single-city trip (research, find_places and climate
in parallel, pick, its own hotel, its own schedule, validate, routes, write), run concurrently.
What is new is the travel day between two cities. It is worked out first, from the city
centres, so each leg's scheduler can be told which hours of its travel days are free:
  - the city being left is free until a buffer before the transfer departs,
  - the city reached is free from the arrival plus a buffer.
After the legs finish, `validate_transfer_days` checks the joined plan independently.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta

from app.graph.deps import GraphDeps
from app.graph.failures import describe_failure, failure_reason
from app.graph.graph import build_graph, run_trip
from app.graph.state import Status, TripState, UserRequest
from app.models.geo import LatLon
from app.planning.models import Pace, TransferItem, Violation
from app.planning.transfers import leg_day_windows, make_transfer, short_name
from app.planning.validator import count_transfer_checks, validate_transfer_days
from app.tools._http import NotFoundError, ToolError

logger = logging.getLogger("waypoint.multicity")


@dataclass
class MultiOutcome:
    status: Status
    legs: list[TripState] = field(default_factory=list)
    transfers: list[TransferItem] = field(default_factory=list)
    violations: list[Violation] = field(default_factory=list)  # TRANSFER_DAY findings
    transfer_checks: int = 0
    error: str | None = None


async def _say(deps: GraphDeps, node: str, phase: str, message: str) -> None:
    if deps.emit:
        await deps.emit(node, phase, message)


async def plan_multi_city(deps: GraphDeps, request: UserRequest) -> MultiOutcome:
    assert request.legs and request.start_date and request.end_date
    legs, tools = request.legs, deps.tools
    pace = request.pace or Pace.BALANCED
    n = len(legs)

    # Arrival date in each city: leg i starts on the day the previous nights run out.
    starts = [request.start_date]
    for leg in legs[:-1]:
        starts.append(starts[-1] + timedelta(days=leg.nights))

    # --- travel days ------------------------------------------------------------------------
    await _say(deps, "transfers", "start", "Working out travel between cities")
    try:
        cities = await asyncio.gather(*(tools.resolve_city(leg.city) for leg in legs))
    except NotFoundError as exc:
        await _say(deps, "transfers", "error", f"Could not find a city on the map: {exc}")
        return MultiOutcome(status="needs_user_input", error=f"Could not find a city: {exc}")
    except ToolError as exc:
        logger.warning("could not look up the cities: %s", exc)
        reason = describe_failure(exc)
        await _say(deps, "transfers", "error", reason)
        return MultiOutcome(status="failed", error=reason)

    transfers: list[TransferItem] = []
    for i in range(n - 1):
        a, b = cities[i], cities[i + 1]
        road = None
        if tools.city_route is not None:
            try:
                route = await tools.city_route(
                    LatLon(lat=a.lat, lon=a.lon), LatLon(lat=b.lat, lon=b.lon)
                )
                road = (route.distance_m / 1000, route.duration_min)
            except Exception as exc:  # noqa: BLE001 - rail/flight estimates still apply
                logger.warning("no road time %s -> %s: %s", legs[i].city, legs[i + 1].city, exc)
        transfers.append(
            make_transfer(
                legs[i].city, legs[i + 1].city, (a.lat, a.lon), (b.lat, b.lon), starts[i + 1], road
            )
        )
    summary = "; ".join(
        f"{short_name(t.from_city)} to {short_name(t.to_city)} about "
        f"{next(o for o in t.options if o.mode == t.chosen_mode).minutes // 60} h "
        f"{next(o for o in t.options if o.mode == t.chosen_mode).minutes % 60:02d} min "
        f"by {t.chosen_mode.value}"
        for t in transfers
    )
    await _say(deps, "transfers", "done", summary)

    # --- the legs, side by side ----------------------------------------------------------------
    total_nights = sum(leg.nights for leg in legs)

    async def run_leg(i: int) -> TripState:
        leg = legs[i]
        city = short_name(leg.city)

        async def emit(node: str, phase: str, message: str) -> None:
            # "research@Agra": the page folds events per city, so legs running side by side
            # keep separate step lists.
            await _say(deps, f"{node}@{city}", phase, message)

        leg_deps = GraphDeps(
            llm=deps.llm, tools=tools, schedule_time_limit_s=deps.schedule_time_limit_s, emit=emit
        )
        end = starts[i + 1] if i < n - 1 else request.end_date
        budget = None
        if request.budget:
            budget = max(round(request.budget * leg.nights / total_nights, 2), 1.0)
        leg_request = UserRequest(
            destination=leg.city,
            start_date=starts[i],
            end_date=end,
            interests=request.interests,
            pace=pace,
            budget=budget,
            must_do=leg.must_do,
            travellers=request.travellers,
        )
        windows = leg_day_windows(
            transfers[i - 1] if i > 0 else None, transfers[i] if i < n - 1 else None, pace
        )
        return await run_trip(build_graph(leg_deps), leg_request, windows)

    results = await asyncio.gather(*(run_leg(i) for i in range(n)), return_exceptions=True)
    for r in results:
        if isinstance(r, BaseException):
            raise r
    states: list[TripState] = list(results)  # type: ignore[arg-type]

    # --- the joined plan -------------------------------------------------------------------------
    plans = [s.plan for s in states]
    violations = validate_transfer_days(plans, transfers) if all(plans) else []
    checks = count_transfer_checks(plans, transfers) if all(plans) else 0

    statuses = {s.status for s in states}
    if "failed" in statuses:
        status: Status = "failed"
    elif statuses == {"complete"} and not violations:
        status = "complete"
    else:
        status = "needs_user_input"
    error = next((r for s in states if (r := failure_reason(s))), None)
    return MultiOutcome(
        status=status,
        error=error,
        legs=states,
        transfers=transfers,
        violations=violations,
        transfer_checks=checks,
    )
