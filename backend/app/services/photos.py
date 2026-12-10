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
from app.tools.wikimedia import photo_for, photo_for_commons_file, photo_for_wikipedia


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
    Wikipedia article's Wikidata image.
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
) -> dict[str, Photo]:
    """Licensed photos for the places that have one, keyed by place id.

    Best effort: a place whose lookup fails or times out simply has no photo. Only photos with
    a known author and licence come back (see wikimedia.py), so each can be credited.
    """
    wanted = [p for p in places if has_photo_reference(p)]
    found: dict[str, Photo] = {}
    gate = _gate()

    async def one(place: Place) -> None:
        async with gate:
            try:
                photo = await cached_place_photo(place, db=db, settings=settings)
            except Exception as exc:  # noqa: BLE001 - a photo must never fail a trip
                logger.warning("photo lookup failed for %s: %s", place.id, exc)
                return
        if photo:
            found[place.id] = photo

    try:
        await asyncio.wait_for(
            asyncio.gather(*(one(p) for p in wanted)), timeout=PHOTO_TIMEOUT_SECONDS
        )
    except TimeoutError:
        logger.warning("photo lookups timed out; keeping the %d found", len(found))
    return found
