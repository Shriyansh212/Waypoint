from datetime import UTC, datetime, timedelta

import httpx

from app.store import cache
from app.tools import search_places

T0 = datetime(2026, 12, 9, tzinfo=UTC)


def fetch_places(run_async, make_client, settings, load_fixture):
    async def go():
        body = load_fixture("search_places_jaipur.1.json")

        def handler(request):
            return httpx.Response(200, json=body)

        async with make_client(handler) as client:
            return await search_places(
                26.9, 75.8, ["tourism.attraction"], client=client, settings=settings
            )

    return run_async(go())


def comparable(places):
    return [p.model_dump(exclude={"fetched_at"}) for p in places]


def test_places_round_trip_through_bson_with_parsed_hours(
    run_async, make_client, settings, load_fixture, fake_db
):
    places = fetch_places(run_async, make_client, settings, load_fixture)

    async def go():
        await cache.upsert_places(fake_db, places)
        return await cache.get_places(fake_db, [p.id for p in places])

    loaded = run_async(go())
    # The fake encodes through real BSON, so this also proves no `time` objects leak in.
    assert comparable(loaded) == comparable(places)
    assert loaded[0].opening_hours.windows[0].open.hour == 9
    assert loaded[0].fetched_at.tzinfo is not None
    assert abs(loaded[0].fetched_at - places[0].fetched_at) < timedelta(milliseconds=2)


def test_the_document_is_keyed_by_provider_id(
    run_async, make_client, settings, load_fixture, fake_db
):
    places = fetch_places(run_async, make_client, settings, load_fixture)
    run_async(cache.upsert_places(fake_db, places))
    assert "geoapify:fixture-hawa-mahal" in fake_db["places"].docs
    assert "id" not in fake_db["places"].docs["geoapify:fixture-hawa-mahal"]


def test_get_places_keeps_requested_order_and_reports_missing_as_none(
    run_async, make_client, settings, load_fixture, fake_db
):
    places = fetch_places(run_async, make_client, settings, load_fixture)
    ids = [p.id for p in places]

    async def go():
        await cache.upsert_places(fake_db, places)
        reordered = await cache.get_places(fake_db, list(reversed(ids)))
        missing = await cache.get_places(fake_db, [*ids, "geoapify:nope"])
        empty = await cache.get_places(fake_db, [])
        return reordered, missing, empty

    reordered, missing, empty = run_async(go())
    assert [p.id for p in reordered] == list(reversed(ids))
    assert missing is None
    assert empty == []


def test_upserting_again_replaces_rather_than_duplicates(
    run_async, make_client, settings, load_fixture, fake_db
):
    places = fetch_places(run_async, make_client, settings, load_fixture)

    async def go():
        await cache.upsert_places(fake_db, places)
        await cache.upsert_places(fake_db, places)

    run_async(go())
    assert len(fake_db["places"].docs) == len(places)


def test_freshness_boundary_is_30_days():
    assert cache.is_fresh(T0, T0 + timedelta(days=29, hours=23))
    assert not cache.is_fresh(T0, T0 + timedelta(days=30))


def test_city_keys_ignore_case_and_extra_whitespace():
    assert cache.city_key("  Jaipur,   India ") == "jaipur, india"


def test_media_refs_survive_the_round_trip(run_async, make_client, settings, load_fixture, fake_db):
    body = load_fixture("live_places_tourism_sights_jaipur.1.json")

    async def go():
        async with make_client(lambda r: httpx.Response(200, json=body)) as client:
            places = await search_places(
                26.9, 75.8, ["tourism.sights"], client=client, settings=settings
            )
        await cache.upsert_places(fake_db, places)
        return places, await cache.get_places(fake_db, [p.id for p in places])

    places, loaded = run_async(go())
    assert comparable(loaded) == comparable(places)
    palace = next(p for p in loaded if p.name == "City Palace")
    assert (palace.wikidata_id, palace.wikipedia) == ("Q2723395", "en:City Palace, Jaipur")
    assert next(p for p in loaded if p.name == "Suraj Pol Gate").commons_file == "Surajpol Gate.png"
