"""Deterministic day scheduler built on OR-Tools' routing solver. Pure: no I/O.

The problem is a vehicle-routing problem with time windows (VRPTW) where a "vehicle" is one
trip day: every vehicle leaves the hotel and must come back to it. The LLM never sets times;
everything here comes from opening hours, visit durations and the travel matrix.

Units: all times are integer minutes since local midnight, because the routing solver only
works with integers.

Modelling summary (each construct is explained where it is built):
  RoutingIndexManager       node <-> solver-index mapping, one shared depot (the hotel)
  RoutingModel              the container for the whole problem
  arc cost callback         objective = total travel time
  time dimension (+slack)   the clock; slack lets a vehicle wait for a place to open
  per-vehicle windows       a place's hours differ by weekday, so they depend on the day
  VehicleVar.RemoveValue    a place closed on a weekday cannot be served by that day's vehicle
  AddDisjunction            makes a place optional at a penalty (this is how places get dropped)
  break intervals           the mandatory lunch, placed by the solver
  guided local search       metaheuristic that escapes local optima within the time limit
"""

from datetime import date, time

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from app.models.geo import TravelMatrix
from app.models.place import HoursConfidence
from app.planning.models import (
    DayPlan,
    Dropped,
    DropReason,
    Hotel,
    ItemConstraint,
    LunchBreak,
    LunchRule,
    ShortlistItem,
    Stop,
)

DEFAULT_DAY_WINDOW = (time(9, 0), time(20, 0))
DEFAULT_LUNCH = LunchRule()

# Places whose hours we could not verify get this window on every day (locked design
# decision). Category-assumed open-access places (parks, viewpoints) get the whole day.
FALLBACK_WINDOW = (9 * 60, 18 * 60)

# Penalties for leaving a place out, in the same unit as the objective (minutes of travel).
# A must-do outweighs anything else the plan could contain, so it is dropped only when it
# cannot fit at all. Other places scale with priority, and 1000 per level is far larger than
# any realistic detour, so priority decides who is dropped first, not geography.
MUST_DO_PENALTY = 1_000_000
PENALTY_PER_PRIORITY = 1_000
COUNT_SPREAD_COST = 30  # per stop on the busiest day, in travel-minute units; see "Count"

# A leg the router could not price (None in the matrix) is made too long to ever fit a day.
UNROUTABLE_MIN = 24 * 60

DEFAULT_TIME_LIMIT_SECONDS = 5


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def _to_time(minutes: int) -> time:
    return time(minutes // 60, minutes % 60)


def _usable_windows(
    item: ShortlistItem, weekday: int, day_start: int, day_end: int
) -> list[tuple[int, int]]:
    """Ranges of possible visit-start times on `weekday`, as (earliest, latest).

    "Latest" is closing time minus the visit duration, so the whole visit fits inside the
    opening window. Everything is clipped to the day window. An empty list means the place
    cannot be visited that day.
    """
    if item.opening_hours is not None and item.hours_confidence == HoursConfidence.VERIFIED:
        # Only verified hours may close a place (design rule: MUST_ALWAYS_CLOSED fires on
        # verified hours only). A weekday with no window is closed.
        opens = [
            (
                _minutes(w.open),
                _minutes(w.close) + (24 * 60 if w.close_next_day else 0),
            )
            for w in item.opening_hours.windows
            if w.weekday == weekday
        ]
    elif item.hours_confidence == HoursConfidence.OPEN_ACCESS_ASSUMED:
        opens = [(day_start, day_end)]
    else:
        opens = [FALLBACK_WINDOW]

    windows = []
    for opening, closing in opens:
        earliest = max(opening, day_start)
        latest = min(closing, day_end) - item.duration_min
        if earliest <= latest:
            windows.append((earliest, latest))
    return sorted(windows)


def _apply_limits(
    per_day: list[list[tuple[int, int]]], days: list[date], limit: ItemConstraint
) -> list[list[tuple[int, int]]]:
    """Narrow a place's usable windows to its fixed day and pinned start."""
    out = []
    for day, windows in zip(days, per_day, strict=True):
        if limit.day is not None and day != limit.day:
            windows = []
        if limit.start is not None:
            at = _minutes(limit.start)
            windows = [(at, at)] if any(lo <= at <= hi for lo, hi in windows) else []
        out.append(windows)
    return out


def schedule(
    shortlist: list[ShortlistItem],
    days: list[date],
    hotel: Hotel,
    matrix: TravelMatrix,
    day_window: tuple[time, time] = DEFAULT_DAY_WINDOW,
    lunch: LunchRule | None = DEFAULT_LUNCH,
    time_limit_seconds: int = DEFAULT_TIME_LIMIT_SECONDS,
    max_stops_per_day: int | None = None,
    day_windows: dict[date, tuple[time, time]] | None = None,
    constraints: dict[str, ItemConstraint] | None = None,
) -> tuple[list[DayPlan], list[Dropped]]:
    """Assign places to days and order them, maximising what fits and minimising travel.

    `max_stops_per_day` is a hard cap per day (the pace maximum); None means no cap. Stops are
    also spread across days: see the "Count" dimension below.

    `day_windows` overrides `day_window` for individual dates: a travel day in a multi-city trip
    is free only before the departure or after the arrival. A window with no length closes the
    day: it gets no stops. Lunch is only planned on days whose window contains the lunch window.

    `constraints` maps a place id to hard limits from a user edit (fixed day, fixed start time,
    fixed position in the day, never dropped). A place whose limits cannot be met on any day is
    reported as dropped (CLOSED_ALL_DAYS) without entering the solver.

    `matrix` is indexed through `hotel.matrix_index` and each item's `matrix_index`.
    Returns one DayPlan per entry of `days` (possibly with no stops) and the places left out.
    """
    day_start, day_end = _minutes(day_window[0]), _minutes(day_window[1])
    if not days:
        raise ValueError("days must not be empty")
    if day_start >= day_end:
        raise ValueError("day_window must start before it ends")
    if lunch is not None:
        if _minutes(lunch.window_start) < day_start or _minutes(lunch.window_end) > day_end:
            raise ValueError("lunch window must lie inside the day window")
        if _minutes(lunch.window_end) - _minutes(lunch.window_start) < lunch.duration_min:
            raise ValueError("lunch window is shorter than the lunch")

    # Per-day bounds (earliest hotel departure, latest hotel return). A day whose override has
    # no length is closed: start == end, so no visit can fit and the route stays empty.
    bounds: list[tuple[int, int]] = []
    for d in days:
        lo, hi = (_minutes(t) for t in (day_windows or {}).get(d, day_window))
        bounds.append((lo, max(lo, hi)))
    clock_min = min(lo for lo, _ in bounds)
    clock_max = max(hi for _, hi in bounds)

    # --- Work out, per place, which days it can be visited and in which time ranges. ------
    # Unusable places never enter the solver; that keeps the model small and the drop
    # reason precise.
    n_days = len(days)
    weekdays = [d.weekday() for d in days]  # Monday = 0, same as HoursWindow.weekday
    active: list[ShortlistItem] = []
    windows: list[list[list[tuple[int, int]]]] = []  # [place][day] -> ranges
    dropped: list[Dropped] = []
    for item in shortlist:
        per_day = [
            _usable_windows(item, wd, lo, hi) for wd, (lo, hi) in zip(weekdays, bounds, strict=True)
        ]
        limit = (constraints or {}).get(item.place_id)
        if limit is not None:
            per_day = _apply_limits(per_day, days, limit)
        if any(per_day):
            active.append(item)
            windows.append(per_day)
        else:
            dropped.append(
                Dropped(
                    place_id=item.place_id,
                    must_do=item.must_do,
                    reason=DropReason.CLOSED_ALL_DAYS,
                )
            )

    # Node 0 is the hotel, nodes 1..n are the active places.
    matrix_rows = [hotel.matrix_index] + [item.matrix_index for item in active]
    travel = [
        [
            UNROUTABLE_MIN
            if matrix.minutes[a][b] is None
            else int(-(-matrix.minutes[a][b] // 1))  # round up so plans never run optimistic
            for b in matrix_rows
        ]
        for a in matrix_rows
    ]
    service = [0] + [item.duration_min for item in active]
    n_nodes = len(matrix_rows)

    # --- Build the routing model. ----------------------------------------------------------
    # RoutingIndexManager translates between our node numbers and the solver's internal
    # indices. Passing one depot (0) for every vehicle means every day starts and ends at the
    # hotel, which is the "one vehicle per day, round trip" requirement.
    manager = pywrapcp.RoutingIndexManager(n_nodes, n_days, 0)
    routing = pywrapcp.RoutingModel(manager)
    solver = routing.solver()

    # Arc cost = pure travel time. Visit durations are deliberately NOT in the cost: they are
    # the same whichever day or order a place is visited, so including them would only add
    # noise. Waiting is free too, which is why the cost callback differs from the time one.
    def travel_cost(from_index: int, to_index: int) -> int:
        return travel[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

    cost_callback = routing.RegisterTransitCallback(travel_cost)
    routing.SetArcCostEvaluatorOfAllVehicles(cost_callback)

    # Time dimension: tracks the clock along each route. Its transit is travel + the visit at
    # the node being left (service time), so the cumul at a node is the moment its visit
    # starts. `slack_max` lets a vehicle idle between legs, which is how it waits for a place
    # to open or for lunch. fix_start_cumul_to_zero=False because the day starts at 09:00,
    # not 00:00. Capacity day_end stops any route running past the end of the day.
    def travel_plus_service(from_index: int, to_index: int) -> int:
        from_node = manager.IndexToNode(from_index)
        return travel[from_node][manager.IndexToNode(to_index)] + service[from_node]

    time_callback = routing.RegisterTransitCallback(travel_plus_service)
    routing.AddDimension(time_callback, clock_max - clock_min, clock_max, False, "Time")
    time_dim = routing.GetDimensionOrDie("Time")

    # Count dimension: how many places a vehicle (day) has visited so far. Each place node
    # adds 1, the hotel adds 0, so the cumul at the end of a route is that day's stop count.
    # Two jobs: (1) the vehicle capacity is the pace maximum, a hard per-day cap, which the
    # time dimension alone does not give (short hops let 8+ stops fit in a day); (2) the global
    # span cost charges COUNT_SPREAD_COST per stop on the busiest day (span = latest end cumul
    # minus earliest start cumul = the largest count), so the solver prefers 2+2+1 to 5+0+0 and
    # does not leave day 1 empty. It is deliberately far below PENALTY_PER_PRIORITY: it may
    # break ties and nudge a split, but it must never make dropping a place look attractive.
    def stop_count(from_index: int) -> int:
        return 0 if manager.IndexToNode(from_index) == 0 else 1

    count_callback = routing.RegisterUnaryTransitCallback(stop_count)
    cap = max_stops_per_day if max_stops_per_day is not None else max(len(active), 1)
    routing.AddDimensionWithVehicleCapacity(count_callback, 0, [cap] * n_days, True, "Count")
    count_dim = routing.GetDimensionOrDie("Count")
    count_dim.SetGlobalSpanCostCoefficient(COUNT_SPREAD_COST)
    # The span only looks at the busiest day, so 2+2+0 and 2+1+1 cost the same on it and the
    # shorter-travel 2+2+0 wins, leaving a day empty. A soft lower bound on every day's count
    # (the even share, rounded down) charges COUNT_SPREAD_COST per stop a day falls short.
    even_share = min(len(active) // n_days, cap)
    if even_share:
        for vehicle in range(n_days):
            count_dim.SetCumulVarSoftLowerBound(routing.End(vehicle), even_share, COUNT_SPREAD_COST)

    for vehicle in range(n_days):
        # Leaving the hotel no earlier than the start of the day; the capacity already
        # forces the return by the end of the day.
        lo, hi = bounds[vehicle]
        time_dim.CumulVar(routing.Start(vehicle)).SetRange(lo, hi)
        time_dim.CumulVar(routing.End(vehicle)).SetRange(lo, hi)
        # Without these the solver is free to leave the hotel or get back at an arbitrary
        # point inside the allowed range, which would make the output non-canonical.
        # Minimising both gives the earliest consistent schedule.
        routing.AddVariableMinimizedByFinalizer(time_dim.CumulVar(routing.Start(vehicle)))
        routing.AddVariableMinimizedByFinalizer(time_dim.CumulVar(routing.End(vehicle)))

    for node, (item, per_day) in enumerate(zip(active, windows, strict=True), start=1):
        index = manager.NodeToIndex(node)
        cumul = time_dim.CumulVar(index)

        open_days = [v for v in range(n_days) if per_day[v]]
        # Closed on a weekday => that day's vehicle may not serve the place. This restricts
        # the allowed vehicles: a hard rule, not a penalty. VehicleVar(index) holds the vehicle
        # that serves the node (-1 when it is dropped), so removing a value from its domain is
        # exactly what RoutingModel.SetAllowedVehiclesForIndex does. We call RemoveValue
        # because that method's Python binding rejects every argument type in OR-Tools 9.15
        # (verified with list, tuple, range and numpy); -1 stays allowed so dropping still works.
        vehicle_var = routing.VehicleVar(index)
        for v in range(n_days):
            if not per_day[v]:
                vehicle_var.RemoveValue(v)

        # A node has ONE cumul variable shared by all vehicles, but opening hours differ by
        # weekday. So: (1) give the variable the loosest range over all days, which prunes the
        # search cheaply, then (2) add, per vehicle, a conditional "if this vehicle serves me,
        # then my start time lies in one of that day's windows".
        hull = (
            min(lo for v in open_days for lo, _ in per_day[v]),
            max(hi for v in open_days for _, hi in per_day[v]),
        )
        cumul.SetRange(*hull)
        for v in open_days:
            if per_day[v] == [hull]:
                continue  # already enforced by the range above
            not_this_vehicle = solver.IsDifferentCstVar(vehicle_var, v)
            in_window = [
                solver.IsGreaterOrEqualCstVar(cumul, lo) * solver.IsLessOrEqualCstVar(cumul, hi)
                for lo, hi in per_day[v]
            ]
            # (vehicle != v) OR (start inside a window). A dropped place has vehicle -1, so
            # the first term holds and it is not constrained, as it should be.
            solver.Add(solver.Sum([not_this_vehicle, *in_window]) >= 1)

        # Disjunction = "this node may be skipped, at this price". It is what makes the model
        # able to drop places when a trip is overloaded instead of reporting infeasibility.
        # Must-dos get a penalty no combination of other places can outweigh.
        limit = (constraints or {}).get(item.place_id)
        required = item.must_do or (limit is not None and limit.required)
        penalty = MUST_DO_PENALTY if required else PENALTY_PER_PRIORITY * item.priority
        routing.AddDisjunction([index], penalty)

        # A fixed position: the Count cumul at a node is how many stops come before it, so
        # position k means "k - 1 before me" on the day it is fixed to.
        if limit is not None and limit.position is not None and limit.day in days:
            v = days.index(limit.day)
            not_this_day = solver.IsDifferentCstVar(vehicle_var, v)
            at_position = solver.IsEqualCstVar(count_dim.CumulVar(index), limit.position - 1)
            solver.Add(solver.Sum([not_this_day, at_position]) >= 1)

    # Lunch: a break interval per vehicle. The solver places it in the slack of the route,
    # never in the middle of a visit; `node_visit_transit` tells it how long each visit is so
    # it can respect that. Start range [window_start, window_end - duration] keeps the whole
    # lunch inside the window.
    break_intervals: dict[int, object] = {}
    if lunch is not None:
        lunch_min = lunch.duration_min
        latest_start = _minutes(lunch.window_end) - lunch_min
        node_visit_transit = [0] * routing.Size()
        for i in range(routing.Size()):
            node_visit_transit[i] = service[manager.IndexToNode(i)]
        for vehicle in range(n_days):
            lo, hi = bounds[vehicle]
            if lo > _minutes(lunch.window_start) or hi < _minutes(lunch.window_end):
                continue  # a partial day (travel day) that does not span the lunch window
            interval = solver.FixedDurationIntervalVar(
                _minutes(lunch.window_start), latest_start, lunch_min, False, f"lunch_{vehicle}"
            )
            time_dim.SetBreakIntervalsOfVehicle([interval], vehicle, node_visit_transit)
            routing.AddIntervalToAssignment(interval)
            break_intervals[vehicle] = interval

    # --- Solve. ------------------------------------------------------------------------------
    params = pywrapcp.DefaultRoutingSearchParameters()
    # Cheap constructive start; GLS then improves it. Both are deterministic.
    params.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    # Guided local search penalises features of local optima (here: arcs that keep showing up)
    # so the search can leave them. Plain local search would stall in the first local optimum.
    params.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    # GLS never terminates by itself, so a time limit is mandatory.
    params.time_limit.FromSeconds(time_limit_seconds)

    assignment = routing.SolveWithParameters(params)
    if assignment is None:
        # Cannot normally happen because every place is optional, but never hide it: a silent
        # empty plan would look like a valid one.
        raise RuntimeError("OR-Tools found no solution")

    # --- Read the solution back. ----------------------------------------------------------------
    assigned: set[int] = set()
    plans: list[DayPlan] = []
    for vehicle, day in enumerate(days):
        index = routing.Start(vehicle)
        hotel_depart = assignment.Min(time_dim.CumulVar(index))
        previous_node, previous_depart = 0, hotel_depart
        stops: list[Stop] = []
        travel_total = 0
        index = assignment.Value(routing.NextVar(index))
        while not routing.IsEnd(index):
            node = manager.IndexToNode(index)
            assigned.add(node)
            leg = travel[previous_node][node]
            start = assignment.Min(time_dim.CumulVar(index))
            depart = start + service[node]
            stops.append(
                Stop(
                    place_id=active[node - 1].place_id,
                    arrive=_to_time(previous_depart + leg),
                    start=_to_time(start),
                    depart=_to_time(depart),
                    travel_min_from_previous=leg,
                )
            )
            travel_total += leg
            previous_node, previous_depart = node, depart
            index = assignment.Value(routing.NextVar(index))

        # The solver's own end time includes the mandatory lunch even on a day that has no
        # stops, so the return time is recomputed from the last visit.
        back = travel[previous_node][0] if stops else 0
        travel_total += back
        hotel_return = previous_depart + back

        lunch_break = None
        if lunch is not None and stops and vehicle in break_intervals:
            lunch_start = assignment.StartValue(break_intervals[vehicle])
            lunch_end = lunch_start + lunch.duration_min
            # Only report lunch if it falls while the traveller is out; a day that ends
            # before the lunch window simply has no lunch stop.
            if lunch_start < hotel_return:
                lunch_break = LunchBreak(start=_to_time(lunch_start), end=_to_time(lunch_end))

        plans.append(
            DayPlan(
                date=day,
                hotel_id=hotel.id,
                hotel_depart=_to_time(hotel_depart),
                hotel_return=_to_time(hotel_return),
                stops=stops,
                lunch=lunch_break,
                travel_min=travel_total,
            )
        )

    for node, item in enumerate(active, start=1):
        if node not in assigned:
            dropped.append(
                Dropped(place_id=item.place_id, must_do=item.must_do, reason=DropReason.NO_ROOM)
            )
    return plans, dropped
