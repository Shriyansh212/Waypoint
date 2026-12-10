"""Turn the graph's final state into the document the API serves."""

from app.graph.nodes import trip_request_for
from app.graph.state import TripCopy, TripState
from app.models.geo import Photo
from app.models.trip import ChecksSummary, PlaceSummary, Source, TripResult
from app.planning.models import TransferItem, Violation
from app.planning.validator import count_checks
from app.services.plan_edit import PlaceSnap, PlanSnapshot

_WIKIVOYAGE = Source(name="Wikivoyage", url="https://en.wikivoyage.org", license="CC BY-SA 4.0")


def build_snapshot(state: TripState) -> PlanSnapshot | None:
    """What an edit needs to re-schedule this city later without the network."""
    stay, cands, req = state.stay, state.candidates, state.request
    if not (stay and cands and state.matrix and req.pace and state.plan):
        return None
    by_id = {p.id: p for p in cands.places}
    return PlanSnapshot(
        hotel=stay.hotel,
        hotel_lat=stay.lat,
        hotel_lon=stay.lon,
        pace=req.pace,
        budget=req.budget,
        day_windows=state.day_windows,
        places={
            e.place_id: PlaceSnap(
                lat=by_id[e.place_id].lat,
                lon=by_id[e.place_id].lon,
                matrix_index=e.matrix_index,
                opening_hours=by_id[e.place_id].opening_hours,
                hours_confidence=by_id[e.place_id].hours_confidence,
            )
            for e in state.shortlist
            if e.place_id in by_id
        },
        matrix=state.matrix,
    )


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
            opening_hours=p.opening_hours,
            opening_hours_raw=p.opening_hours_raw,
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


def merge_legs(
    legs: list[TripResult],
    transfers: list[TransferItem],
    transfer_violations: list[Violation],
    transfer_checks: int,
) -> TripResult:
    """One result for a multi-city trip: the per-city results unchanged in `legs`, and a merged
    top-level view (every day in date order, every place) for readers that want the whole trip,
    such as the chat assistant and the summary cards."""
    errors = sum(v.severity == "error" for v in transfer_violations)
    warnings = len(transfer_violations) - errors
    first = legs[0]

    seen_places: set[str] = set()
    places = []
    for leg in legs:
        for p in leg.places:
            if p.id not in seen_places:
                seen_places.add(p.id)
                places.append(p)

    texts = None
    if any(leg.texts for leg in legs):
        texts = TripCopy()
        for leg in legs:
            if leg.texts:
                texts.day_intros |= leg.texts.day_intros
                texts.place_tips |= leg.texts.place_tips
                texts.packing_list += [
                    x for x in leg.texts.packing_list if x not in texts.packing_list
                ]

    sources: list[Source] = []
    for leg in legs:
        for src in leg.sources:
            if src not in sources:
                sources.append(src)
    if any(t.options for t in transfers):
        sources.append(
            Source(name="Road times: OpenRouteService", url="https://openrouteservice.org")
        )

    checks_total = sum(leg.checks.total for leg in legs) + transfer_checks
    failed = sum(leg.checks.failed for leg in legs) + errors
    return TripResult(
        city=" → ".join((leg.city or "").split(",")[0] for leg in legs),
        days=sorted((d for leg in legs for d in leg.days), key=lambda d: d.date),
        places=places,
        shortlist=[e for leg in legs for e in leg.shortlist],
        dropped=[d for leg in legs for d in leg.dropped],
        unmatched_must_dos=[m for leg in legs for m in leg.unmatched_must_dos],
        stay=first.stay,
        texts=texts,
        brief=first.brief,
        climate=first.climate,
        checks=ChecksSummary(
            total=checks_total,
            passed=max(checks_total - failed, 0),
            failed=failed,
            warnings=sum(leg.checks.warnings for leg in legs) + warnings,
            items=[v for leg in legs for v in leg.checks.items] + transfer_violations,
        ),
        attempts=[a for leg in legs for a in leg.attempts],
        estimated_cost_usd=round(sum(leg.estimated_cost_usd for leg in legs), 2),
        geoapify_credits=sum(leg.geoapify_credits for leg in legs),
        sources=sources,
        transfers=transfers,
        legs=legs,
    )
