from datetime import UTC

import httpx
import pytest

from app.models.place import HoursConfidence, HoursParseStatus
from app.tools import geocode, place_details, search_places


def test_geocode_maps_the_top_result(run_async, make_client, settings, load_fixture):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=load_fixture("geocode_jaipur.1.json"))

    async def go():
        async with make_client(handler) as client:
            return await geocode("Jaipur", client=client, settings=settings)

    result = run_async(go())
    assert (result.lat, result.lon) == (26.9154, 75.7888)
    assert result.country_code == "in"
    assert result.timezone == "Asia/Kolkata"
    assert result.source == "geoapify"
    assert result.fetched_at.tzinfo is UTC
    params = seen[0].url.params
    assert params["text"] == "Jaipur"
    assert params["limit"] == "1"


@pytest.fixture
def jaipur_places(run_async, make_client, settings, load_fixture):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=load_fixture("search_places_jaipur.1.json"))

    async def go():
        async with make_client(handler) as client:
            return await search_places(
                26.9124, 75.7873, ["tourism.attraction"], 20, client=client, settings=settings
            )

    places = run_async(go())
    return {p.name: p for p in places}, seen


def test_search_sends_category_circle_bias_and_limit(jaipur_places):
    _, seen = jaipur_places
    params = seen[0].url.params
    assert params["categories"] == "tourism.attraction"
    assert params["filter"] == "circle:75.7873,26.9124,5000"  # lon,lat order
    assert params["bias"] == "proximity:75.7873,26.9124"
    assert params["limit"] == "20"


def test_search_drops_unnamed_features(jaipur_places):
    by_name, _ = jaipur_places
    assert sorted(by_name) == ["Amer Fort", "City Palace", "Hawa Mahal", "Jantar Mantar"]


def test_every_place_records_source_and_fetched_at(jaipur_places):
    by_name, _ = jaipur_places
    for place in by_name.values():
        assert place.source == "geoapify"
        assert place.fetched_at.tzinfo is UTC
        assert place.id.startswith("geoapify:")


def test_place_with_parseable_hours_is_verified(jaipur_places):
    hawa = jaipur_places[0]["Hawa Mahal"]
    assert hawa.id == "geoapify:fixture-hawa-mahal"
    assert hawa.hours_parse_status is HoursParseStatus.PARSED
    assert hawa.hours_confidence is HoursConfidence.VERIFIED
    assert len(hawa.opening_hours.windows) == 7
    assert hawa.opening_hours_raw == "Mo-Su 09:00-16:30"
    assert hawa.website == "https://example.org/hawa-mahal"
    assert hawa.wikidata_id == "Q1000001"
    assert hawa.categories == ["tourism", "tourism.attraction"]
    assert (hawa.lat, hawa.lon) == (26.9239, 75.8267)


def test_public_holiday_rule_survives_into_the_place(jaipur_places):
    assert jaipur_places[0]["City Palace"].opening_hours.ph_off is True


def test_unparseable_hours_are_unparsed_and_unknown(jaipur_places):
    jantar = jaipur_places[0]["Jantar Mantar"]
    assert jantar.hours_parse_status is HoursParseStatus.UNPARSED
    assert jantar.hours_confidence is HoursConfidence.UNKNOWN
    assert jantar.opening_hours is None
    assert jantar.opening_hours_raw == "Mo-Su sunrise-sunset"  # kept for inspection


def test_missing_hours_and_invalid_wikidata_id(jaipur_places):
    amer = jaipur_places[0]["Amer Fort"]
    assert amer.hours_parse_status is HoursParseStatus.MISSING
    assert amer.hours_confidence is HoursConfidence.UNKNOWN
    assert amer.opening_hours_raw is None
    assert amer.wikidata_id is None  # "not-a-qid" rejected


def test_search_validates_arguments(run_async, settings):
    async def go(**kwargs):
        await search_places(
            0, 0, kwargs.pop("categories", ["catering.cafe"]), settings=settings, **kwargs
        )

    with pytest.raises(ValueError):
        run_async(go(categories=[]))
    with pytest.raises(ValueError):
        run_async(go(limit=0))
    with pytest.raises(ValueError):
        run_async(go(limit=501))


@pytest.mark.parametrize("given", ["geoapify:fixture-hawa-mahal", "fixture-hawa-mahal"])
def test_place_details_accepts_canonical_or_bare_id(
    run_async, make_client, settings, load_fixture, given
):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=load_fixture("place_details_jaipur.1.json"))

    async def go():
        async with make_client(handler) as client:
            return await place_details(given, client=client, settings=settings)

    details = run_async(go())
    assert seen[0].url.params["id"] == "fixture-hawa-mahal"
    assert details.id == "geoapify:fixture-hawa-mahal"
    assert details.website == "https://example.org/hawa-mahal"
    assert details.wikidata_id == "Q1000001"
    assert details.hours_confidence is HoursConfidence.VERIFIED
    assert details.fetched_at.tzinfo is UTC
    windows = details.opening_hours.windows
    assert len(windows) == 11  # Mo-Fr split day, Sa, Su off
    assert all(w.weekday != 6 for w in windows)
