from datetime import UTC

import httpx
import pytest

from app.models.place import HoursConfidence, HoursParseStatus
from app.tools import autocomplete, geocode, place_details, search_places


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


# ---- real Geoapify responses recorded for Jaipur (live_* fixtures) ----------------------


def parse_live(run_async, make_client, settings, load_fixture, fixture):
    async def go():
        body = load_fixture(fixture)
        async with make_client(lambda r: httpx.Response(200, json=body)) as client:
            return await search_places(26.9, 75.8, ["x"], client=client, settings=settings)

    return {p.name: p for p in run_async(go())}


@pytest.fixture
def live_sights(run_async, make_client, settings, load_fixture):
    return parse_live(
        run_async, make_client, settings, load_fixture, "live_places_tourism_sights_jaipur.1.json"
    )


def test_live_city_palace_has_media_refs_but_no_hours(live_sights):
    palace = live_sights["City Palace"]
    assert palace.wikidata_id == "Q2723395"
    assert palace.wikipedia == "en:City Palace, Jaipur"
    assert palace.website == "https://www.royaljaipur.in/"
    # OSM simply has no opening_hours tag here: this is missing upstream data, not a parse failure.
    assert palace.hours_parse_status is HoursParseStatus.MISSING
    assert palace.hours_confidence is HoursConfidence.UNKNOWN
    assert palace.opening_hours_raw is None


def test_live_image_tags_become_commons_files_only_when_they_point_at_commons(live_sights):
    assert live_sights["Suraj Pol Gate"].commons_file == "Surajpol Gate.png"
    assert live_sights["Paanch Batti"].commons_file is None  # image hosted on a university site
    assert live_sights["Paanch Batti"].wikidata_id is None


def test_live_sights_with_only_a_wikidata_id(live_sights):
    royal = live_sights["Royal Gaitor"]
    assert royal.wikidata_id == "Q12424215"
    assert royal.wikipedia is None


def test_live_wikipedia_tag_without_wikidata_is_kept(
    run_async, make_client, settings, load_fixture
):
    historic = parse_live(
        run_async,
        make_client,
        settings,
        load_fixture,
        "live_places_building_historic_jaipur.1.json",
    )
    fort = historic["Nahargah Fort"]
    assert fort.wikipedia == "fr:Fort Nahargarh"
    assert fort.wikidata_id is None


def test_live_cafe_hours_all_parse(run_async, make_client, settings, load_fixture):
    cafes = parse_live(
        run_async, make_client, settings, load_fixture, "live_places_catering_cafe_jaipur.1.json"
    )
    verified = {n: p for n, p in cafes.items() if p.hours_confidence is HoursConfidence.VERIFIED}
    # 20 features, 2 unnamed dropped = 18 places; two share a name, so 17 dict entries.
    assert len(cafes) == 17
    assert {p.opening_hours_raw for p in verified.values()} == {
        "Mo-Su 09:00-22:00",
        "Mo-Su 08:00-21:00",
        "24/7",
        "Mo-Su 07:00-22:00",
    }
    assert all(len(p.opening_hours.windows) == 7 for p in verified.values())
    # Nothing was left unparsed: every hours string Geoapify returned is a form we support.
    assert not [p for p in cafes.values() if p.hours_parse_status is HoursParseStatus.UNPARSED]


def test_live_place_details_adds_nothing_the_search_did_not_have(
    run_async, make_client, settings, load_fixture
):
    async def go(fixture, place_id):
        body = load_fixture(fixture)
        async with make_client(lambda r: httpx.Response(200, json=body)) as client:
            return await place_details(place_id, client=client, settings=settings)

    palace = run_async(go("live_place_details_city_palace.1.json", "geoapify:abc"))
    assert palace.wikidata_id == "Q2723395"
    assert palace.wikipedia == "en:City Palace, Jaipur"
    assert palace.website == "https://www.royaljaipur.in/"
    assert palace.hours_parse_status is HoursParseStatus.MISSING

    restaurant = run_async(go("live_place_details_ganesh_restaurant.1.json", "geoapify:def"))
    assert restaurant.hours_parse_status is HoursParseStatus.MISSING
    assert restaurant.wikidata_id is restaurant.wikipedia is restaurant.commons_file is None


def test_autocomplete_cities_and_places_near_a_point(run_async, make_client, settings):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "city": "Jaipur",
                        "address_line1": "Jaipur",
                        "address_line2": "Rajasthan, India",
                        "formatted": "Jaipur, Rajasthan, India",
                        "lat": 26.9,
                        "lon": 75.8,
                    },
                    {
                        "name": "City Palace",
                        "address_line2": "Jaipur, India",
                        "lat": 26.92,
                        "lon": 75.82,
                    },
                    {"name": "No coordinates"},
                    {"lat": 1, "lon": 2},  # nothing to show as a title
                ]
            },
        )

    async def go(**kw):
        async with make_client(handler) as client:
            return await autocomplete("jai", client=client, settings=settings, **kw)

    cities = run_async(go(cities_only=True))
    run_async(go(near=(26.9, 75.8)))  # second request: restricted to a circle

    assert [(c.title, c.subtitle) for c in cities] == [
        ("Jaipur", "Rajasthan, India"),
        ("City Palace", "Jaipur, India"),
    ]
    assert seen[0].url.params["type"] == "city" and "filter" not in seen[0].url.params
    assert seen[1].url.params["filter"] == "circle:75.8,26.9,30000"
    assert seen[1].url.params["bias"] == "proximity:75.8,26.9"
    assert "type" not in seen[1].url.params


def _feature(place_id, name):
    return {
        "type": "Feature",
        "properties": {"place_id": place_id, "name": name, "lat": 38.7, "lon": -9.1},
        "geometry": {"type": "Point", "coordinates": [-9.1, 38.7]},
    }


def test_a_place_named_only_by_a_number_is_kept_and_a_malformed_one_is_skipped(settings):
    """Found live (Lisbon): a tram line named "113" came back as a JSON number and failed the
    whole city. A name is text; one bad feature costs itself, not the others."""
    from datetime import datetime

    from app.tools.geoapify import _to_place

    now = datetime(2026, 12, 1, tzinfo=UTC)
    numbered = _to_place(_feature("a", 113), now)
    fine = _to_place(_feature("b", "Belém Tower"), now)
    odd_types = [_to_place(_feature("c", v), now) for v in (None, "", "  ", True, ["x"], {"y": 1})]
    bad_hours = _feature("d", "Odd Place")
    bad_hours["properties"]["categories"] = "not-a-list"

    assert numbered is not None and numbered.name == "113"
    assert fine is not None and fine.name == "Belém Tower"
    assert odd_types == [None] * 6
    assert _to_place(bad_hours, now) is None  # rejected by the model: skipped, not raised
