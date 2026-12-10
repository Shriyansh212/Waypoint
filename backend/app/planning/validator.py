"""Plan validator. Pure: no I/O, and it must stay independent of the scheduler.

It checks any plan against the same rules, whoever produced it: OR-Tools output or a plain
LLM plan in the evaluation. So it imports only the data types, never `scheduler`.

Rules and severity:
  CLOSED            error    a visit is not inside an opening window (verified hours only)
  TRANSFER          error    gap between stops shorter than the matrix travel time
  DAY_TOO_LONG      error    hotel departure to return exceeds the pace limit
  BUDGET            error    estimated cost exceeds the budget
  MUST_DO_MISSING   error    a must-do is not scheduled
  UNKNOWN_PLACE     error    a stop names a place we have no data for
  TRANSFER_DAY      error    sightseeing inside a city-to-city transfer window (multi-city;
                             see validate_transfer_days)
  UNVERIFIED_HOURS  warning  the place's hours could not be verified
"""

from collections.abc import Mapping
from datetime import date, time

from app.data.currency import format_rupees, round_estimate_inr, usd_to_inr
from app.models.geo import TravelMatrix
from app.models.place import HoursConfidence
from app.planning.models import (
    MAX_DAY_MINUTES,
    DayPlan,
    PlaceFacts,
    Severity,
    TransferItem,
    TripRequest,
    Violation,
    ViolationCode,
)

_EPSILON = 1e-9


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _error(code: ViolationCode, item: str, message: str, day: date | None = None) -> Violation:
    return Violation(code=code, severity=Severity.ERROR, item=item, message=message, day=day)


def _open_windows(place: PlaceFacts, weekday: int) -> list[tuple[int, int]]:
    """Opening windows on `weekday`, in minutes since midnight (may run past 24:00).

    A window that runs past midnight on the previous weekday also covers the early hours
    of this one, so it is included as (0, close).
    """
    assert place.opening_hours is not None
    windows = []
    for w in place.opening_hours.windows:
        if w.weekday == weekday:
            close = _minutes(w.close) + (24 * 60 if w.close_next_day else 0)
            windows.append((_minutes(w.open), close))
        elif w.close_next_day and w.weekday == (weekday - 1) % 7:
            windows.append((0, _minutes(w.close)))
    return windows


def _leg_violation(
    matrix: TravelMatrix,
    from_index: int,
    to_index: int,
    left_at: int,
    due_at: int,
    from_name: str,
    to_name: str,
    item: str,
    day: date,
) -> Violation | None:
    """TRANSFER: the time between leaving one point and the next visit must cover the trip."""
    needed = matrix.minutes[from_index][to_index]
    if needed is None:
        return _error(
            ViolationCode.TRANSFER, item, f"No route is known from {from_name} to {to_name}.", day
        )
    if due_at - left_at < needed - _EPSILON:
        return _error(
            ViolationCode.TRANSFER,
            item,
            f"Only {due_at - left_at} min between leaving {from_name} ({_clock(left_at)}) and "
            f"{to_name} ({_clock(due_at)}), but the trip takes {needed:.0f} min.",
            day,
        )
    return None


def _is_verified(place: PlaceFacts) -> bool:
    return place.hours_confidence == HoursConfidence.VERIFIED and place.opening_hours is not None


def validate(
    plan: list[DayPlan],
    request: TripRequest,
    places: Mapping[str, PlaceFacts],
    matrix: TravelMatrix,
) -> list[Violation]:
    """Return every violation in `plan`, errors and warnings, in a stable order."""
    violations: list[Violation] = []
    hotel_index = request.hotel.matrix_index
    scheduled: set[str] = set()
    warned: set[str] = set()
    total_cost = 0.0

    for day in plan:
        label = f"day:{day.date.isoformat()}"

        # DAY_TOO_LONG: the limit depends on pace. Measured hotel to hotel so travel and
        # lunch count; that is the length of the traveller's day.
        length = _minutes(day.hotel_return) - _minutes(day.hotel_depart)
        limit = MAX_DAY_MINUTES[request.pace]
        if length > limit:
            violations.append(
                _error(
                    ViolationCode.DAY_TOO_LONG,
                    label,
                    f"{day.date:%A} runs {length // 60}h{length % 60:02d}m "
                    f"({_clock(_minutes(day.hotel_depart))}-{_clock(_minutes(day.hotel_return))}), "
                    f"over the {limit // 60}h limit for a {request.pace.value} pace.",
                    day.date,
                )
            )

        # Walk the day as a chain: hotel -> stop -> ... -> hotel. Each leg needs a gap at
        # least as long as the matrix travel time.
        previous_index = hotel_index
        previous_end = _minutes(day.hotel_depart)
        previous_name = request.hotel.name or "the hotel"

        for stop in day.stops:
            place = places.get(stop.place_id)
            if place is None:
                violations.append(
                    _error(
                        ViolationCode.UNKNOWN_PLACE,
                        stop.place_id,
                        f"{stop.place_id} is not a place we have data for, so it cannot be "
                        "checked.",
                        day.date,
                    )
                )
                continue

            scheduled.add(place.id)
            total_cost += place.estimated_cost or 0.0
            name = place.name or place.id
            start, end = _minutes(stop.start), _minutes(stop.depart)

            leg = _leg_violation(
                matrix,
                previous_index,
                place.matrix_index,
                previous_end,
                start,
                previous_name,
                name,
                place.id,
                day.date,
            )
            if leg:
                violations.append(leg)

            # CLOSED: only verified hours can close a place. The whole visit must sit inside
            # one opening window, which also catches a visit that starts open but runs past
            # closing. Unverified hours are reported as a warning instead.
            if _is_verified(place):
                windows = _open_windows(place, day.date.weekday())
                if not any(o <= start and end <= c for o, c in windows):
                    if windows:
                        hours = ", ".join(
                            f"{_clock(o)}-{_clock(c % (24 * 60))}" for o, c in windows
                        )
                        reason = f"it is open {hours}"
                    else:
                        reason = "it is closed all day"
                    violations.append(
                        _error(
                            ViolationCode.CLOSED,
                            place.id,
                            f"{name} is visited {_clock(start)}-{_clock(end)} on "
                            f"{day.date:%A}, but {reason}.",
                            day.date,
                        )
                    )
            elif place.id not in warned:
                warned.add(place.id)
                violations.append(
                    Violation(
                        code=ViolationCode.UNVERIFIED_HOURS,
                        severity=Severity.WARNING,
                        item=place.id,
                        message=f"Opening hours for {name} could not be verified; check "
                        "before you go.",
                        day=day.date,
                    )
                )

            previous_index, previous_end, previous_name = place.matrix_index, end, name

        # The way back to the hotel is a leg too.
        if day.stops and previous_index != hotel_index:
            leg = _leg_violation(
                matrix,
                previous_index,
                hotel_index,
                previous_end,
                _minutes(day.hotel_return),
                previous_name,
                request.hotel.name or "the hotel",
                day.stops[-1].place_id,
                day.date,
            )
            if leg:
                violations.append(leg)

    # MUST_DO_MISSING: judged over the whole trip, not per day.
    for place_id in request.must_do_ids:
        if place_id not in scheduled:
            name = places[place_id].name if place_id in places else place_id
            violations.append(
                _error(
                    ViolationCode.MUST_DO_MISSING,
                    place_id,
                    f"Must-do {name or place_id} is not in the itinerary.",
                )
            )

    # BUDGET: a sum of per-place estimates, so say so in the message.
    if request.budget is not None and total_cost > request.budget + _EPSILON:
        violations.append(
            _error(
                ViolationCode.BUDGET,
                "trip",
                f"Estimated costs total about {format_rupees(round_estimate_inr(total_cost))}, "
                f"over the budget of {format_rupees(round(usd_to_inr(request.budget)))}. "
                "These are estimates, not quoted prices.",
            )
        )

    return violations


def has_errors(violations: list[Violation]) -> bool:
    return any(v.severity == Severity.ERROR for v in violations)


def count_checks(plan: list[DayPlan], request: TripRequest) -> int:
    """How many rule checks `validate` applies to this plan.

    A check is one rule applied to one item: each stop is checked against its opening hours
    and for the transfer into it; each non-empty day for the return leg; each day for its
    length; the trip once for budget (when there is one); and each must-do for presence.
    Used to report "N checks passed".
    """
    stops = sum(len(d.stops) for d in plan)
    returns = sum(1 for d in plan if d.stops)
    budget = 1 if request.budget is not None else 0
    return 2 * stops + returns + len(plan) + budget + len(request.must_do_ids)


def validate_transfer_days(
    legs: list[list[DayPlan]], transfers: list[TransferItem]
) -> list[Violation]:
    """TRANSFER_DAY: on a travel day nothing may be scheduled inside the transfer window.

    `legs[i]` is city i's plan and `transfers[i]` is the journey from city i to city i+1, on a
    date that is the last day of `legs[i]` and the first day of `legs[i + 1]`. In the city being
    left everything, hotel return included, must be over by the departure time; in the city
    reached nothing may start (or leave the hotel) before the arrival time. Together that means
    no stop overlaps the window between them.
    """
    violations: list[Violation] = []
    for i, transfer in enumerate(transfers):
        go, come = _minutes(transfer.depart), _minutes(transfer.arrive)
        route = f"{transfer.from_city.split(',')[0]} to {transfer.to_city.split(',')[0]}"
        window = f"{_clock(go)}-{_clock(come)}"
        leaving = next((d for d in legs[i] if d.date == transfer.date), None)
        reaching = next((d for d in legs[i + 1] if d.date == transfer.date), None)

        def bad(item: str, what: str, transfer=transfer, route=route, window=window):
            violations.append(
                _error(
                    ViolationCode.TRANSFER_DAY,
                    item,
                    f"On the {route} travel day ({window}): {what}.",
                    transfer.date,
                )
            )

        if leaving is not None:
            for stop in leaving.stops:
                if _minutes(stop.depart) > go:
                    bad(
                        stop.place_id,
                        f"a visit runs until {_clock(_minutes(stop.depart))}, after the "
                        f"transfer leaves at {_clock(go)}",
                    )
            if leaving.stops and _minutes(leaving.hotel_return) > go:
                bad(
                    f"day:{transfer.date.isoformat()}",
                    f"the traveller is back at the hotel at "
                    f"{_clock(_minutes(leaving.hotel_return))}, after the transfer leaves",
                )
        if reaching is not None:
            for stop in reaching.stops:
                if _minutes(stop.start) < come:
                    bad(
                        stop.place_id,
                        f"a visit starts at {_clock(_minutes(stop.start))}, before the "
                        f"transfer arrives at {_clock(come)}",
                    )
            if reaching.stops and _minutes(reaching.hotel_depart) < come:
                bad(
                    f"day:{transfer.date.isoformat()}",
                    f"the traveller leaves the hotel at "
                    f"{_clock(_minutes(reaching.hotel_depart))}, before the transfer arrives",
                )
    return violations


def count_transfer_checks(legs: list[list[DayPlan]], transfers: list[TransferItem]) -> int:
    """Checks applied by `validate_transfer_days`: each stop on a travel day, per transfer, plus
    the hotel return and the hotel departure."""
    total = 0
    for i, transfer in enumerate(transfers):
        for plan in (legs[i], legs[i + 1]):
            day = next((d for d in plan if d.date == transfer.date), None)
            total += (len(day.stops) + 1) if day else 0
    return total
