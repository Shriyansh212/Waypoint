"""choose_stay: plain code, no LLM. The area is the one closest to the shortlist's centre."""

import math
from datetime import date, timedelta
from urllib.parse import quote, urlencode

from app.graph.state import BookingLink, Lodging, Stay
from app.models.place import Place
from app.planning.models import Hotel

ALTERNATIVES = 3
EARTH_RADIUS_M = 6_371_000


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def centroid(points: list[tuple[float, float]]) -> tuple[float, float]:
    """Mean of the coordinates. Adequate at city scale; it is not a geodesic centre."""
    return (
        sum(lat for lat, _ in points) / len(points),
        sum(lon for _, lon in points) / len(points),
    )


def booking_links(
    query: str, centre: tuple[float, float], start: date, end: date, travellers: int
) -> list[BookingLink]:
    """Search links, not bookings: the traveller finishes on the site. Check-out is at least
    one day after check-in, which the sites require."""
    checkin, checkout = start, max(end, start + timedelta(days=1))
    dates = {"checkin": checkin.isoformat(), "checkout": checkout.isoformat()}
    return [
        BookingLink(
            site="Booking.com",
            url="https://www.booking.com/searchresults.html?"
            + urlencode({"ss": query, **dates, "group_adults": travellers}),
        ),
        BookingLink(
            site="Airbnb",
            url=f"https://www.airbnb.com/s/{quote(query)}/homes?"
            + urlencode({**dates, "adults": travellers}),
        ),
        BookingLink(
            site="Google Maps",
            url=f"https://www.google.com/maps/search/hotels/@{centre[0]:.5f},{centre[1]:.5f},15z",
        ),
    ]


def build_stay(
    centre: tuple[float, float],
    pool: list[Place],
    city: str,
    start: date,
    end: date,
    travellers: int,
) -> Stay:
    """The lodging nearest the centre becomes the hotel the scheduler routes from.

    With no lodging found, the centre itself stands in so scheduling can still run; the
    stay is then marked `centre_fallback` and the links search the city instead.
    """
    ranked = sorted(
        (p for p in pool if p.name.strip()),
        key=lambda p: (haversine_m(centre[0], centre[1], p.lat, p.lon), p.id),
    )
    lodgings = [
        Lodging(
            place_id=p.id,
            name=p.name,
            lat=p.lat,
            lon=p.lon,
            address=p.address,
            distance_to_centre_m=round(haversine_m(centre[0], centre[1], p.lat, p.lon)),
        )
        for p in ranked
    ]
    if lodgings:
        best = lodgings[0]
        return Stay(
            hotel=Hotel(id=best.place_id, name=best.name, matrix_index=0),
            lat=best.lat,
            lon=best.lon,
            source="lodging",
            centre_lat=centre[0],
            centre_lon=centre[1],
            alternatives=lodgings[1 : 1 + ALTERNATIVES],
            links=booking_links(f"{best.name}, {city}", centre, start, end, travellers),
            pool=pool,
        )
    return Stay(
        hotel=Hotel(id="centre", name=f"Centre of {city}", matrix_index=0),
        lat=centre[0],
        lon=centre[1],
        source="centre_fallback",
        centre_lat=centre[0],
        centre_lon=centre[1],
        alternatives=[],
        links=booking_links(city, centre, start, end, travellers),
        pool=pool,
    )
