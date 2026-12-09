"""Travel days between the cities of a multi-city trip. Pure: no I/O.

Only the road time is measured (OpenRouteService, passed in by the caller). Rail and flight
have no free live API, so they are estimates from the straight-line distance, always labelled
as such, with links to search sites that have the two cities (and, where the site takes one,
the date) filled in.
"""

import math
from datetime import date, time
from urllib.parse import quote, quote_plus

from app.planning.models import (
    DAY_START,
    LATEST_DAY_END,
    MAX_DAY_MINUTES,
    Pace,
    TransferItem,
    TransferLink,
    TransferMode,
    TransferOption,
)

EARTH_RADIUS_KM = 6371.0088

RAIL_MAX_KM = 1500  # past this a train is not a day trip; no rail estimate is offered
RAIL_KMH = 60  # a deliberately plain average over express and ordinary services
RAIL_DETOUR = 1.2  # tracks are longer than the straight line
RAIL_OVERHEAD_MIN = 30  # boarding and waiting

FLIGHT_MIN_KM = 400  # below this nobody flies
FLIGHT_KMH = 750
FLIGHT_OVERHEAD_MIN = 180  # to the airport, check-in, security, and into the other city

LONG_HOP_MIN = 150  # a journey longer than this takes the morning and leaves at LONG_DEPART
LONG_DEPART = time(9, 0)
SHORT_DEPART = time(13, 0)  # a short hop leaves after a morning of sightseeing
BUFFER_MIN = 60  # to reach the station before leaving; to reach the hotel after arriving
MIN_USEFUL_WINDOW = 90  # a partial day shorter than this is not worth scheduling


def _hm(minutes: int) -> time:
    m = max(0, min(minutes, 24 * 60 - 1))
    return time(m // 60, m % 60)


def _min(t: time) -> int:
    return t.hour * 60 + t.minute


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    (lat1, lon1), (lat2, lon2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(h))


def short_name(city: str) -> str:
    return city.split(",")[0].strip()


def links_for(mode: TransferMode, origin: str, dest: str, on: date) -> list[TransferLink]:
    """Search pages with both cities filled in. Only the flight and rail searches take a date."""
    a, b = short_name(origin), short_name(dest)
    day = on.isoformat()
    rome2rio = TransferLink(
        label="Rome2Rio: all options", url=f"https://www.rome2rio.com/map/{quote(a)}/{quote(b)}"
    )
    if mode == TransferMode.ROAD:
        return [
            TransferLink(
                label="Google Maps directions",
                url="https://www.google.com/maps/dir/?api=1"
                f"&origin={quote_plus(a)}&destination={quote_plus(b)}&travelmode=driving",
            )
        ]
    if mode == TransferMode.RAIL:
        query = quote_plus(f"train from {a} to {b} on {day}")
        return [
            TransferLink(
                label=f"Search trains for {day}",
                url=f"https://www.google.com/search?q={query}",
            ),
            rome2rio,
        ]
    return [
        TransferLink(
            label=f"Google Flights for {day}",
            url="https://www.google.com/travel/flights?q="
            + quote(f"Flights from {a} to {b} on {day}"),
        ),
        rome2rio,
    ]


def build_options(
    origin: str,
    dest: str,
    origin_pt: tuple[float, float],
    dest_pt: tuple[float, float],
    on: date,
    road: tuple[float, float] | None,
) -> list[TransferOption]:
    """Every option we can offer. `road` is (km, minutes) from the router, or None if it failed."""
    straight = haversine_km(origin_pt, dest_pt)
    options: list[TransferOption] = []
    if road is not None:
        km, minutes = road
        options.append(
            TransferOption(
                mode=TransferMode.ROAD,
                minutes=max(1, round(minutes)),
                distance_km=round(km, 1),
                estimated=False,
                basis="Driving time from OpenRouteService, without stops or heavy traffic",
                links=links_for(TransferMode.ROAD, origin, dest, on),
            )
        )
    if straight <= RAIL_MAX_KM:
        km = straight * RAIL_DETOUR
        options.append(
            TransferOption(
                mode=TransferMode.RAIL,
                minutes=round(km / RAIL_KMH * 60 + RAIL_OVERHEAD_MIN),
                distance_km=round(km, 1),
                estimated=True,
                basis=f"Estimate from distance: about {RAIL_KMH} km/h plus {RAIL_OVERHEAD_MIN} min "
                "boarding. Real timetables differ; check before you go.",
                links=links_for(TransferMode.RAIL, origin, dest, on),
            )
        )
    if straight >= FLIGHT_MIN_KM:
        options.append(
            TransferOption(
                mode=TransferMode.FLIGHT,
                minutes=round(straight / FLIGHT_KMH * 60 + FLIGHT_OVERHEAD_MIN),
                distance_km=round(straight, 1),
                estimated=True,
                basis=f"Estimate from distance: about {FLIGHT_KMH} km/h in the air plus "
                f"{FLIGHT_OVERHEAD_MIN // 60} h for airports. Real flights may not exist.",
                links=links_for(TransferMode.FLIGHT, origin, dest, on),
            )
        )
    return options


def make_transfer(
    origin: str,
    dest: str,
    origin_pt: tuple[float, float],
    dest_pt: tuple[float, float],
    on: date,
    road: tuple[float, float] | None,
) -> TransferItem:
    """The travel day: the fastest option sets the times, the rest are shown as alternatives."""
    options = build_options(origin, dest, origin_pt, dest_pt, on, road)
    best = min(options, key=lambda o: o.minutes)
    depart = _min(LONG_DEPART if best.minutes > LONG_HOP_MIN else SHORT_DEPART)
    # Rail is capped at 1500 km and anything over 400 km also gets a flight, so the fastest
    # option never runs past midnight from a 09:00 start.
    arrive = depart + best.minutes
    return TransferItem(
        date=on,
        from_city=origin,
        to_city=dest,
        options=options,
        chosen_mode=best.mode,
        depart=_hm(depart),
        arrive=_hm(arrive),
    )


def leg_day_windows(
    arriving: TransferItem | None,
    departing: TransferItem | None,
    pace: Pace,
) -> dict[date, tuple[time, time]]:
    """Per-date (earliest hotel departure, latest hotel return) for one city's travel days.

    Arrival day: free from arrival plus a buffer, for at most the pace's day length.
    Departure day: free from the normal start until a buffer before the transfer leaves.
    A window shorter than MIN_USEFUL_WINDOW is closed (no length), so that day has no stops.
    """
    windows: dict[date, tuple[time, time]] = {}
    if arriving is not None:
        start = _min(arriving.arrive) + BUFFER_MIN
        end = min(start + MAX_DAY_MINUTES[pace], _min(LATEST_DAY_END))
        windows[arriving.date] = (
            (_hm(start), _hm(end)) if end - start >= MIN_USEFUL_WINDOW else (_hm(start), _hm(start))
        )
    if departing is not None:
        start, end = _min(DAY_START), _min(departing.depart) - BUFFER_MIN
        windows[departing.date] = (
            (DAY_START, _hm(end)) if end - start >= MIN_USEFUL_WINDOW else (DAY_START, DAY_START)
        )
    return windows
