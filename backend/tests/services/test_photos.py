import asyncio
from datetime import UTC, datetime, timedelta

import httpx

from app.models.place import Place
from app.services.photos import cached_photo
from app.store.cache import PHOTOS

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

    async def slow_lookup(place, *, db, settings, client=None):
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


# ---- Wikimedia failures and identification ---------------------------------------------------


def _place(n: int, name: str | None = None, **refs) -> Place:
    return Place(
        id=f"geoapify:p{n}",
        name=name or f"Place {n}",
        lat=0,
        lon=0,
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
        hours_confidence="unknown",
        **refs,
    )


def _route_clients_through(monkeypatch, handler):
    """Make every httpx client the data tools create use `handler` instead of the network, so
    what `photos_for_places` builds for itself (headers and all) can be inspected."""
    from app.tools import _http

    real = httpx.AsyncClient
    monkeypatch.setattr(
        _http.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )


def test_rate_limited_lookups_cost_the_photo_not_the_trip_and_are_not_cached(
    run_async, settings, fake_db, monkeypatch
):
    from app.services.photos import photos_for_places

    agent = "Waypoint-test/1.0 (https://example.test/contact)"
    settings = settings.model_copy(update={"http_user_agent": agent})
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(429, text="Too many requests")

    _route_clients_through(monkeypatch, handler)
    places = [_place(1, wikidata_id="Q9141"), _place(2, wikidata_id="Q1")]

    found = run_async(photos_for_places(places, db=fake_db, settings=settings))

    assert found == {}  # no exception: a photo must never fail a trip
    assert seen and all(r.headers["user-agent"] == agent for r in seen)
    assert fake_db[PHOTOS].docs == {}  # a failed lookup is not remembered as "no photo"


def test_a_wikimedia_timeout_leaves_the_place_without_a_photo(
    run_async, settings, fake_db, monkeypatch
):
    from app.services.photos import photos_for_places

    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    _route_clients_through(monkeypatch, handler)
    found = run_async(
        photos_for_places([_place(1, wikidata_id="Q9141")], db=fake_db, settings=settings)
    )
    assert found == {}


def test_the_batch_deadline_keeps_the_photos_already_found(
    run_async, settings, fake_db, monkeypatch
):
    from app.models.geo import Photo
    from app.services import photos

    photo = Photo(
        url="https://upload.example/a.jpg",
        original_url="https://upload.example/a-full.jpg",
        author="A",
        license="CC BY-SA 4.0",
        source_url="https://commons.example/a",
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    )

    async def lookup(place, *, db, settings, client=None):
        if place.id == "geoapify:p1":
            return photo
        await asyncio.sleep(3600)  # Wikimedia never answers for the second place

    monkeypatch.setattr(photos, "cached_place_photo", lookup)
    monkeypatch.setattr(photos, "PHOTO_TIMEOUT_SECONDS", 0.05)
    found = run_async(
        photos.photos_for_places(
            [_place(1, wikidata_id="Q1"), _place(2, wikidata_id="Q2")],
            db=fake_db,
            settings=settings,
        )
    )
    assert list(found) == ["geoapify:p1"]


# ---- places with no Wikimedia tag: a name-checked photo from a nearby article -----------------


def test_names_match_needs_the_same_place_not_just_the_same_kind_of_place():
    from app.tools.wikimedia import names_match

    assert names_match("Pink Square Mall", "Pink Square")
    assert names_match("Nahargarh Fort", "Nahargarh Fort, Jaipur")
    assert not names_match("City Palace", "Hawa Mahal")
    assert not names_match("Fort", "Amer Fort")  # "fort" alone names no particular place
    assert not names_match("Gandhi Park", "Gandhi Circle Hotel")
    assert not names_match("", "Anything")


def _nearby_router(load_fixture, pages):
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.host == "en.wikipedia.org":
            return httpx.Response(200, json={"query": {"pages": pages}})
        return httpx.Response(200, json=load_fixture("photo_taj_mahal.2.json"))

    handler.seen = seen
    return handler


def _lookup_near(run_async, make_client, settings, fake_db, handler, place):
    from app.services.photos import cached_place_photo

    async def go():
        async with make_client(handler) as client:
            return await cached_place_photo(place, db=fake_db, client=client, settings=settings)

    return run_async(go())


def test_a_place_with_no_tags_gets_the_photo_of_its_matching_nearby_article(
    run_async, make_client, settings, fake_db, load_fixture
):
    pages = [
        {"title": "Some Hotel", "pageimage": "Hotel.jpg"},
        {"title": "Pink Square", "pageimage": "Pink_Square.jpg"},
    ]
    handler = _nearby_router(load_fixture, pages)
    place = _place(1, name="Pink Square Mall")
    photo = _lookup_near(run_async, make_client, settings, fake_db, handler, place)
    assert photo is not None and photo.license
    commons = [r for r in handler.seen if r.url.host == "commons.wikimedia.org"]
    assert "Pink_Square.jpg" in str(commons[0].url)  # the matching article's image, not the hotel's


def test_a_nearby_article_about_something_else_gives_no_photo(
    run_async, make_client, settings, fake_db, load_fixture
):
    handler = _nearby_router(load_fixture, [{"title": "Hawa Mahal", "pageimage": "HM.jpg"}])
    place = _place(1, name="Pink Square Mall")
    assert _lookup_near(run_async, make_client, settings, fake_db, handler, place) is None
    assert all(r.url.host != "commons.wikimedia.org" for r in handler.seen)
