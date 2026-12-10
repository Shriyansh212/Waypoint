import asyncio
import logging
import weakref
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime

import httpx
from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings
from app.models.geo import Photo
from app.models.place import MediaRefs, Place
from app.store import cache
from app.tools._http import client_scope, resolve_settings
from app.tools.wikimedia import (
    photo_for,
    photo_for_commons_file,
    photo_for_name_near,
    photo_for_wikipedia,
)


async def _cached(
    db: AsyncDatabase,
    key: str,
    now: datetime,
    fetch: Callable[[], Awaitable[Photo | None]],
) -> Photo | None:
    found, photo = await cache.get_photo(db, key, now)
    if found:
        return photo
    photo = await fetch()
    await cache.put_photo(db, key, photo, now)  # a 'no photo' answer is cached too
    return photo


async def cached_photo(
    wikidata_id: str,
    *,
    db: AsyncDatabase,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> Photo | None:
    """photo_for with a 30-day Mongo cache."""
    return await _cached(
        db,
        wikidata_id,
        now or datetime.now(UTC),
        lambda: photo_for(wikidata_id, client=client, settings=settings),
    )


def has_photo_reference(refs: MediaRefs) -> bool:
    return bool(refs.wikidata_id or refs.commons_file or refs.wikipedia)


async def cached_place_photo(
    refs: MediaRefs,
    *,
    db: AsyncDatabase,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> Photo | None:
    """A photo for a place, trying each reference OSM gave us until one yields a picture.

    Order: Wikidata image, then a Commons file named in the `image` tag, then (only when
    there is no Wikidata id, since the article would resolve to the same item) the
    Wikipedia article's Wikidata image. Last, for a place that has a name and position (a
    `Place`), the lead image of the nearby Wikipedia article whose title matches its name.
    """
    now = now or datetime.now(UTC)
    attempts: list[tuple[str, Callable[[], Awaitable[Photo | None]]]] = []
    if refs.wikidata_id:
        qid = refs.wikidata_id
        attempts.append((qid, lambda: photo_for(qid, client=client, settings=settings)))
    if refs.commons_file:
        name = refs.commons_file
        attempts.append(
            (f"file:{name}", lambda: photo_for_commons_file(name, client=client, settings=settings))
        )
    if refs.wikipedia and not refs.wikidata_id:
        tag = refs.wikipedia
        attempts.append(
            (f"wp:{tag}", lambda: photo_for_wikipedia(tag, client=client, settings=settings))
        )
    place_name = getattr(refs, "name", None)
    place_id = getattr(refs, "id", None)
    lat, lon = getattr(refs, "lat", None), getattr(refs, "lon", None)
    if place_name and place_id and lat is not None and lon is not None:
        attempts.append(
            (
                f"near:{place_id}",
                lambda: photo_for_name_near(place_name, lat, lon, client=client, settings=settings),
            )
        )
    for key, fetch in attempts:
        photo = await _cached(db, key, now, fetch)
        if photo:
            return photo
    return None


# Wikimedia rate-limits by caller, not by trip: with several trips being planned at once, a gate
# per call would let the lookups add up (live test: five simultaneous trips drew HTTP 429 and
# most places lost their photo). One gate per event loop is shared by every trip.
PHOTO_CONCURRENCY = 4
_gates: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _gate() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    if loop not in _gates:
        _gates[loop] = asyncio.Semaphore(PHOTO_CONCURRENCY)
    return _gates[loop]


PHOTO_TIMEOUT_SECONDS = 25.0

logger = logging.getLogger("waypoint.photos")


async def photos_for_places(
    places: Iterable[Place],
    *,
    db: AsyncDatabase,
    settings: Settings | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Photo]:
    """Licensed photos for the places that have one, keyed by place id.

    Best effort: a place whose lookup fails (HTTP 429 included) or times out simply has no photo,
    and a failed lookup is not cached, so the next trip tries again. Only photos with a known
    author and licence come back (see wikimedia.py), so each can be credited.

    One HTTP client serves the whole batch: connections are reused, and every request carries the
    descriptive User-Agent from `HTTP_USER_AGENT`, which Wikimedia asks of automated callers.
    """
    settings = resolve_settings(settings)
    # Every named place is tried: the ones OSM tagged with Wikimedia references directly, the
    # rest by a name-checked look at nearby Wikipedia articles.
    wanted = [p for p in places if has_photo_reference(p) or getattr(p, "name", None)]
    found: dict[str, Photo] = {}
    if not wanted:
        return found
    gate = _gate()

    async def one(place: Place, http: httpx.AsyncClient) -> None:
        async with gate:
            try:
                photo = await cached_place_photo(place, db=db, client=http, settings=settings)
            except Exception as exc:  # noqa: BLE001 - a photo must never fail a trip
                logger.warning("photo lookup failed for %s: %s", place.id, exc)
                return
        if photo:
            found[place.id] = photo

    async with client_scope(client, settings) as http:
        try:
            await asyncio.wait_for(
                asyncio.gather(*(one(p, http) for p in wanted)), timeout=PHOTO_TIMEOUT_SECONDS
            )
        except TimeoutError:
            logger.warning("photo lookups timed out; keeping the %d found", len(found))
    return found
