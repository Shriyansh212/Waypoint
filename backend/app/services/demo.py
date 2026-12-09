"""Demo trips: a finished trip turned into a static, read-only file plus a landing-page card.

The files are served by the frontend host (Vercel), not by the API, so they appear instantly
even while the free backend is asleep. They have the same shape as GET /api/shared/{id}.
"""

from typing import Any

from pydantic import BaseModel

from app.models.geo import Photo
from app.models.trip import SharedRequest, SharedTripResponse, TripResult

# Debug and bookkeeping fields that never leave the server, even for a public plan.
_PRIVATE = {"attempts": True, "geoapify_credits": True}
PRIVATE_RESULT_FIELDS = {**_PRIVATE, "legs": {"__all__": _PRIVATE}}  # per-city results too


class DemoCard(BaseModel):
    slug: str
    title: str
    destination: str
    start_date: str
    end_date: str
    days: int
    stops: int
    travellers: int
    interests: list[str]
    estimated_cost_usd: float
    cover: Photo | None  # a licensed Commons photo of a scheduled place, with its credit


def export_trip(request: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """The public view of a trip, as JSON-ready data."""
    shared = SharedTripResponse(
        status="complete",
        request=SharedRequest.model_validate(request),
        result=TripResult.model_validate(result),
    )
    return shared.model_dump(mode="json", exclude={"result": PRIVATE_RESULT_FIELDS})


def make_card(slug: str, title: str, request: dict[str, Any], result: dict[str, Any]) -> DemoCard:
    trip = SharedTripResponse(
        status="complete",
        request=SharedRequest.model_validate(request),
        result=TripResult.model_validate(result),
    )
    photos = {p.id: p.photo for p in trip.result.places if p.photo}
    scheduled = [s.place_id for d in trip.result.days for s in d.stops]
    cover = next((photos[i] for i in scheduled if i in photos), None)
    return DemoCard(
        slug=slug,
        title=title,
        destination=trip.request.destination or title,
        start_date=trip.request.start_date.isoformat(),
        end_date=trip.request.end_date.isoformat(),
        days=len(trip.result.days),
        stops=len(scheduled),
        travellers=trip.request.travellers,
        interests=trip.request.interests,
        estimated_cost_usd=trip.result.estimated_cost_usd,
        cover=cover,
    )
