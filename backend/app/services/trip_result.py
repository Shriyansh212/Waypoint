"""Turn the graph's final state into the document the API serves."""

from app.graph.nodes import trip_request_for
from app.graph.state import TripState
from app.models.geo import Photo
from app.models.trip import ChecksSummary, PlaceSummary, Source, TripResult
from app.planning.validator import count_checks

_WIKIVOYAGE = Source(name="Wikivoyage", url="https://en.wikivoyage.org", license="CC BY-SA 4.0")


def build_result(state: TripState, photos: dict[str, Photo] | None = None) -> TripResult:
    candidates = state.candidates
    by_id = {p.id: p for p in candidates.places} if candidates else {}

    places = [
        PlaceSummary(
            id=p.id,
            name=p.name,
            lat=p.lat,
            lon=p.lon,
            address=p.address,
            categories=p.categories,
            website=p.website,
            hours_confidence=p.hours_confidence,
            photo=(photos or {}).get(p.id),
        )
        for e in state.shortlist
        if (p := by_id.get(e.place_id))
    ]

    errors = sum(v.severity == "error" for v in state.violations)
    warnings = len(state.violations) - errors
    total = 0
    if state.stay is not None and state.request.pace is not None:
        total = count_checks(state.plan, trip_request_for(state, state.shortlist))

    scheduled = {s.place_id for d in state.plan for s in d.stops}
    cost = sum(e.est_cost for e in state.shortlist if e.place_id in scheduled)

    sources: list[Source] = []
    if state.brief:
        sources.append(_WIKIVOYAGE)
        sources += [
            Source(name=s.title, url=s.url, license="CC BY-SA 4.0") for s in state.brief.sources
        ]
    if candidates:
        sources += [
            Source(name="Places: Geoapify", url="https://www.geoapify.com"),
            Source(
                name="Map data: OpenStreetMap contributors",
                url="https://www.openstreetmap.org/copyright",
                license="ODbL",
            ),
        ]
    if state.matrix is not None:
        sources.append(
            Source(
                name="Travel times and routes: OpenRouteService", url="https://openrouteservice.org"
            )
        )
    if photos:
        sources.append(
            Source(name="Photos: Wikimedia Commons", url="https://commons.wikimedia.org")
        )
    if state.climate:
        sources.append(
            Source(name="Weather: Open-Meteo", url="https://open-meteo.com", license="CC BY 4.0")
        )

    return TripResult(
        city=state.city.name if state.city else None,
        days=state.plan,
        places=places,
        shortlist=state.shortlist,
        dropped=state.dropped,
        unmatched_must_dos=state.unmatched_must_dos,
        stay=state.stay,
        texts=state.texts,
        brief=state.brief,
        climate=state.climate,
        checks=ChecksSummary(
            total=total,
            passed=max(total - errors, 0),
            failed=errors,
            warnings=warnings,
            items=state.violations,
        ),
        attempts=state.history,
        estimated_cost_usd=round(cost, 2),
        geoapify_credits=candidates.credits.total if candidates else 0,
        sources=sources,
    )
