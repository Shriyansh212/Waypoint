import asyncio
from datetime import UTC, datetime, timedelta

import httpx

from app.models.place import Place
from app.services.photos import cached_photo

T0 = datetime(2026, 12, 9, tzinfo=UTC)


def serve(load_fixture, claims=None):
    requests = []
    claims_body = claims if claims is not None else load_fixture("photo_taj_mahal.1.json")
    commons_body = load_fixture("photo_taj_mahal.2.json")

    def handler(request):
        requests.append(request)
        body = claims_body if request.url.host == "www.wikidata.org" else commons_body
        return httpx.Response(200, json=body)

    handler.requests = requests
    return handler


def lookup(run_async, make_client, settings, fake_db, handler, now):
    async def go():
        async with make_client(handler) as client:
            return await cached_photo(
                "Q9141", db=fake_db, client=client, settings=settings, now=now
            )

    return run_async(go())


def test_second_lookup_is_served_from_the_cache(
    run_async, make_client, settings, fake_db, load_fixture
):
    handler = serve(load_fixture)
    first = lookup(run_async, make_client, settings, fake_db, handler, T0)
    assert len(handler.requests) == 2  # Wikidata + Commons

    second = lookup(run_async, make_client, settings, fake_db, handler, T0 + timedelta(days=1))
    assert len(handler.requests) == 2  # nothing new
    assert second.license == first.license == "CC BY-SA 3.0"
    assert second.url == first.url


def test_a_missing_photo_is_cached_too(run_async, make_client, settings, fake_db, load_fixture):
    handler = serve(load_fixture, claims={"claims": {}})
    assert lookup(run_async, make_client, settings, fake_db, handler, T0) is None
    assert lookup(run_async, make_client, settings, fake_db, handler, T0) is None
    assert len(handler.requests) == 1


def test_photo_cache_expires_after_30_days(run_async, make_client, settings, fake_db, load_fixture):
    handler = serve(load_fixture)
    lookup(run_async, make_client, settings, fake_db, handler, T0)
    lookup(run_async, make_client, settings, fake_db, handler, T0 + timedelta(days=31))
    assert len(handler.requests) == 4


# ---- cached_place_photo: try each reference OSM gave us -----------------------------------


from app.models.place import MediaRefs  # noqa: E402
from app.services.photos import cached_place_photo, has_photo_reference  # noqa: E402


def wikimedia_router(load_fixture, *, claims=None, commons=None, wikipedia=None, seen=None):
    claims = claims if claims is not None else load_fixture("photo_taj_mahal.1.json")
    commons = commons if commons is not None else load_fixture("photo_taj_mahal.2.json")
    wikipedia = (
        wikipedia if wikipedia is not None else load_fixture("photo_nahargah_wikipedia.1.json")
    )
    seen = seen if seen is not None else []

    def handler(request):
        seen.append(request.url.host)
        host = request.url.host
        body = (
            claims
            if host == "www.wikidata.org"
            else wikipedia
            if host.endswith("wikipedia.org")
            else commons
        )
        return httpx.Response(200, json=body)

    handler.seen = seen
    return handler


def place_photo(run_async, make_client, settings, fake_db, handler, refs, now=T0):
    async def go():
        async with make_client(handler) as client:
            return await cached_place_photo(
                refs, db=fake_db, client=client, settings=settings, now=now
            )

    return run_async(go())


def test_has_photo_reference():
    assert has_photo_reference(MediaRefs(wikidata_id="Q1"))
    assert has_photo_reference(MediaRefs(wikipedia="en:X"))
    assert has_photo_reference(MediaRefs(commons_file="X.jpg"))
    assert not has_photo_reference(MediaRefs())


def test_a_wikidata_id_is_tried_first_and_cached(
    run_async, make_client, settings, fake_db, load_fixture
):
    handler = wikimedia_router(load_fixture)
    refs = MediaRefs(wikidata_id="Q9141", commons_file="Other.jpg", wikipedia="en:Taj Mahal")
    photo = place_photo(run_async, make_client, settings, fake_db, handler, refs)
    assert photo.license == "CC BY-SA 3.0"
    assert handler.seen == ["www.wikidata.org", "commons.wikimedia.org"]  # stopped at the first hit

    place_photo(
        run_async, make_client, settings, fake_db, handler, refs, now=T0 + timedelta(days=1)
    )
    assert len(handler.seen) == 2  # second lookup served from the cache


def test_wikipedia_tag_is_used_when_there_is_no_wikidata_id(
    run_async, make_client, settings, fake_db, load_fixture
):
    handler = wikimedia_router(load_fixture)
    refs = MediaRefs(wikipedia="fr:Fort Nahargarh")
    assert place_photo(run_async, make_client, settings, fake_db, handler, refs) is not None
    assert handler.seen == ["fr.wikipedia.org", "www.wikidata.org", "commons.wikimedia.org"]


def test_wikipedia_is_skipped_when_a_wikidata_id_already_failed(
    run_async, make_client, settings, fake_db, load_fixture
):
    # Same entity either way, so a second lookup through the article would repeat the miss.
    handler = wikimedia_router(load_fixture, claims={"claims": {}})
    refs = MediaRefs(wikidata_id="Q1", wikipedia="en:X")
    assert place_photo(run_async, make_client, settings, fake_db, handler, refs) is None
    assert handler.seen == ["www.wikidata.org"]


def test_falls_through_to_the_commons_file_when_wikidata_has_no_image(
    run_async, make_client, settings, fake_db, load_fixture
):
    handler = wikimedia_router(load_fixture, claims={"claims": {}})
    refs = MediaRefs(wikidata_id="Q1", commons_file="Taj Mahal, Agra, India edit3.jpg")
    photo = place_photo(run_async, make_client, settings, fake_db, handler, refs)
    assert photo is not None
    assert handler.seen == ["www.wikidata.org", "commons.wikimedia.org"]


def test_a_dead_commons_file_is_cached_as_no_photo(
    run_async, make_client, settings, fake_db, load_fixture
):
    handler = wikimedia_router(load_fixture, commons=load_fixture("photo_suraj_pol_file.1.json"))
    refs = MediaRefs(commons_file="Surajpol Gate.png")
    assert place_photo(run_async, make_client, settings, fake_db, handler, refs) is None
    assert place_photo(run_async, make_client, settings, fake_db, handler, refs) is None
    assert handler.seen == ["commons.wikimedia.org"]  # the miss is cached


def test_a_place_with_no_references_makes_no_requests(
    run_async, make_client, settings, fake_db, load_fixture
):
    handler = wikimedia_router(load_fixture)
    assert place_photo(run_async, make_client, settings, fake_db, handler, MediaRefs()) is None
    assert handler.seen == []


def test_simultaneous_trips_share_one_limit_on_photo_lookups(
    run_async, settings, fake_db, monkeypatch
):
    """Five trips each wanting ten photos must not put fifty requests to Wikimedia in flight."""
    from app.services import photos

    busy, peak = 0, 0

    async def slow_lookup(place, *, db, settings):
        nonlocal busy, peak
        busy += 1
        peak = max(peak, busy)
        await asyncio.sleep(0.01)
        busy -= 1
        return None

    monkeypatch.setattr(photos, "cached_place_photo", slow_lookup)
    monkeypatch.setattr(photos, "has_photo_reference", lambda p: True)

    def trip(n):
        return [
            Place(
                id=f"geoapify:{n}-{i}",
                name="x",
                lat=0,
                lon=0,
                fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
                hours_confidence="unknown",
            )
            for i in range(10)
        ]

    async def go():
        await asyncio.gather(
            *(photos.photos_for_places(trip(n), db=fake_db, settings=settings) for n in range(5))
        )

    run_async(go())
    assert 1 < peak <= photos.PHOTO_CONCURRENCY
