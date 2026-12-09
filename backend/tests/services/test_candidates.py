import copy
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.services.candidates import find_candidates

T0 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


@pytest.fixture
def geoapify(load_fixture):
    """A fake Geoapify. Each category returns its own set of places (ids suffixed by category)."""
    requests: list[httpx.Request] = []
    geocode_body = load_fixture("geocode_jaipur.1.json")
    places_body = load_fixture("search_places_jaipur.1.json")

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/geocode/search"):
            return httpx.Response(200, json=geocode_body)
        category = request.url.params["categories"]
        body = copy.deepcopy(places_body)
        for feature in body["features"]:
            feature["properties"]["place_id"] += f"-{category}"
        return httpx.Response(200, json=body)

    def places_requests():
        return [r for r in requests if "/v2/places" in r.url.path]

    def geocode_requests():
        return [r for r in requests if r.url.path.endswith("/geocode/search")]

    handler.requests = requests
    handler.places_requests = places_requests
    handler.geocode_requests = geocode_requests
    return handler


@pytest.fixture
def find(run_async, make_client, settings, fake_db, geoapify):
    def _find(interests=("history", "food"), city="Jaipur", **kwargs):
        async def go():
            async with make_client(geoapify) as client:
                return await find_candidates(
                    city, list(interests), db=fake_db, client=client, settings=settings, **kwargs
                )

        return run_async(go())

    return _find


def requested_categories(geoapify):
    return sorted(r.url.params["categories"] for r in geoapify.places_requests())


def comparable(places):
    return [p.model_dump(exclude={"fetched_at"}) for p in places]


def test_cold_run_fetches_the_city_and_every_category(find, geoapify):
    result = find(now=T0)

    assert len(geoapify.geocode_requests()) == 1
    assert requested_categories(geoapify) == [
        "building.historic",
        "catering.cafe",
        "catering.restaurant",
        "tourism.sights",
    ]
    assert result.city_cache == "miss"
    assert set(result.category_cache.values()) == {"miss"}
    assert result.city.timezone == "Asia/Kolkata"
    assert len(result.places) == 16  # 4 named places x 4 categories, unnamed ones dropped
    assert len(result.by_interest["history"]) == 8
    assert len(result.by_interest["food"]) == 8


def test_cold_run_logs_credits_and_persists_them_under_the_trip(find, fake_db):
    result = find(now=T0, trip_id="trip-42")

    # 1 geocode + 4 places requests; each returned 5 features = 1 block of 20.
    assert result.credits.total == 5
    assert result.credits.by_endpoint() == {"geoapify.geocode": 1, "geoapify.places": 4}
    assert all(e.trip_id == "trip-42" for e in result.credits.events)

    logged = list(fake_db["credit_log"].docs.values())
    assert len(logged) == 5
    assert {d["trip_id"] for d in logged} == {"trip-42"}
    assert sum(d["credits"] for d in logged) == 5
    assert isinstance(logged[0]["at"], datetime)


def test_credit_events_are_emitted_to_the_log(find, caplog):
    with caplog.at_level("INFO", logger="waypoint.credits"):
        find(now=T0, trip_id="trip-7")
    messages = [r.getMessage() for r in caplog.records if r.name == "waypoint.credits"]
    assert len(messages) == 5
    assert any("endpoint=geoapify.geocode" in m and "trip=trip-7" in m for m in messages)


def test_warm_run_makes_no_calls_and_costs_nothing(find, geoapify):
    cold = find(now=T0)
    calls_after_cold = len(geoapify.requests)

    warm = find(now=T0 + timedelta(days=1))

    assert len(geoapify.requests) == calls_after_cold  # no new HTTP at all
    assert warm.credits.total == 0
    assert warm.city_cache == "hit"
    assert set(warm.category_cache.values()) == {"hit"}
    assert comparable(warm.places) == comparable(cold.places)
    assert warm.by_interest == cold.by_interest


def test_cached_places_keep_parsed_opening_hours(find):
    find(now=T0)
    warm = find(now=T0)
    hawa = next(p for p in warm.places if p.name == "Hawa Mahal")
    assert len(hawa.opening_hours.windows) == 7
    assert hawa.hours_confidence == "verified"
    assert hawa.fetched_at.tzinfo is not None


def test_only_missing_categories_are_fetched(find, geoapify):
    find(("history",), now=T0)
    geoapify.requests.clear()

    result = find(("history", "food"), now=T0)

    assert requested_categories(geoapify) == ["catering.cafe", "catering.restaurant"]
    assert geoapify.geocode_requests() == []  # city was cached
    assert result.category_cache == {
        "building.historic": "hit",
        "tourism.sights": "hit",
        "catering.restaurant": "miss",
        "catering.cafe": "miss",
    }
    assert result.credits.by_endpoint() == {"geoapify.places": 2}


def test_records_older_than_30_days_are_refreshed(find, geoapify):
    find(now=T0)
    geoapify.requests.clear()

    find(now=T0 + timedelta(days=29))
    assert geoapify.requests == []  # still fresh

    result = find(now=T0 + timedelta(days=31))
    assert len(geoapify.geocode_requests()) == 1
    assert len(geoapify.places_requests()) == 4
    assert result.city_cache == "miss"
    assert set(result.category_cache.values()) == {"miss"}


def test_a_larger_limit_than_cached_refetches_but_a_smaller_one_does_not(find, geoapify):
    find(("food",), now=T0, per_category_limit=20)
    geoapify.requests.clear()

    small = find(("food",), now=T0, per_category_limit=5)
    assert geoapify.requests == []
    assert all(len(ids) <= 10 for ids in small.by_interest.values())  # 2 categories x 5

    find(("food",), now=T0, per_category_limit=50)
    assert len(geoapify.places_requests()) == 2


def test_a_different_radius_is_a_different_search(find, geoapify):
    find(("markets",), now=T0, radius_m=5000)
    geoapify.requests.clear()
    find(("markets",), now=T0, radius_m=10000)
    assert len(geoapify.places_requests()) == 1


def test_a_cached_search_whose_places_vanished_is_refetched(find, fake_db, geoapify):
    cold = find(("markets",), now=T0)
    fake_db["places"].docs.pop(cold.places[0].id)
    geoapify.requests.clear()

    result = find(("markets",), now=T0)
    assert len(geoapify.places_requests()) == 1
    assert result.category_cache == {"commercial.marketplace": "miss"}


def test_a_category_shared_by_two_interests_is_searched_once(find, geoapify):
    result = find(("shopping", "markets"), now=T0)
    assert requested_categories(geoapify) == ["commercial.marketplace", "commercial.shopping_mall"]
    # The marketplace places appear under both interests but only once in the pool.
    shared = set(result.by_interest["shopping"]) & set(result.by_interest["markets"])
    assert len(shared) == 4
    assert len(result.places) == 8


def test_unknown_or_empty_interests_fail_before_any_request(find, geoapify):
    with pytest.raises(ValueError, match=r"unknown interests \['skydiving'\]"):
        find(("history", "skydiving"))
    with pytest.raises(ValueError, match="must not be empty"):
        find(())
    assert geoapify.requests == []


def test_city_names_are_cached_case_and_whitespace_insensitively(find, geoapify):
    find(("markets",), city="Jaipur", now=T0)
    geoapify.requests.clear()
    result = find(("markets",), city="  jaipur ", now=T0)
    assert geoapify.requests == []
    assert result.city_cache == "hit"


def test_searches_cached_before_the_schema_change_are_refetched(find, fake_db, geoapify):
    find(("markets",), now=T0)
    for doc in fake_db["place_queries"].docs.values():
        doc["schema"] = 1  # as written by an older version, before wikipedia/commons_file existed
    geoapify.requests.clear()

    result = find(("markets",), now=T0)
    assert len(geoapify.places_requests()) == 1
    assert geoapify.geocode_requests() == []  # the city itself is still valid
    assert result.category_cache == {"commercial.marketplace": "miss"}

    for doc in fake_db["place_queries"].docs.values():
        del doc["schema"]  # records from before schemas were tracked at all
    geoapify.requests.clear()
    find(("markets",), now=T0)
    assert len(geoapify.places_requests()) == 1
