"""Second chance for place photos.

Photos are looked up once, while a trip is planned, and Wikimedia sometimes answers 429 or times
out. Without this, a place that lost that race would show an icon forever. When a finished trip
is opened and some of its places still have no photo, this tries those places again in the
background (at most MAX_TRIES times, a minute apart) and stores whatever it finds. The page asks
for the trip again a little later and the pictures replace the icons.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings
from app.services.photos import photos_for_places
from app.store import cache
from app.store.trips import TRIPS

logger = logging.getLogger("waypoint.photos")

MAX_TRIES = 3
RETRY_AFTER = timedelta(seconds=60)


def _results(doc: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(path in the document, result) for the trip's result and each city's result."""
    result = doc.get("result") or {}
    found = [("result", result)]
    found += [(f"result.legs.{i}", leg) for i, leg in enumerate(result.get("legs") or [])]
    return found


def missing_photo_ids(doc: dict[str, Any]) -> set[str]:
    if doc.get("status") != "complete":
        return set()
    missing: set[str] = set()
    for _, result in _results(doc):
        planned = {
            s.get("place_id") for d in result.get("days") or [] for s in d.get("stops") or []
        }  # only places in the plan were ever looked up
        missing |= {
            p["id"]
            for p in result.get("places") or []
            if not p.get("photo") and p.get("id") in planned
        }
    return missing


async def claim(db: AsyncDatabase, trip_id: str, now: datetime) -> bool:
    """Take the right to retry: false if it was tried recently or too many times already.

    Compare-and-set on the attempt count, so two page loads at once cannot both run it."""
    doc = await db[TRIPS].find_one({"_id": trip_id}, {"plan_data": 0, "versions": 0})
    if not doc:
        return False
    tried = doc.get("photo_retry")
    if tried is None:
        guard: dict[str, Any] = {"photo_retry": {"$exists": False}}
        count = 0
    else:
        last = tried["at"]
        last = last if last.tzinfo else last.replace(tzinfo=UTC)
        if tried["n"] >= MAX_TRIES or last > now - RETRY_AFTER:
            return False
        guard = {"photo_retry.n": tried["n"]}
        count = tried["n"]
    outcome = await db[TRIPS].update_one(
        {"_id": trip_id, **guard},
        {"$set": {"photo_retry": {"n": count + 1, "at": now}}},
    )
    return outcome.matched_count == 1


async def backfill(db: AsyncDatabase, trip_id: str, settings: Settings | None = None) -> int:
    """Look again for the photos a trip is missing. Returns how many were found."""
    doc = await db[TRIPS].find_one({"_id": trip_id}, {"plan_data": 0, "versions": 0})
    if not doc:
        return 0
    ids = sorted(missing_photo_ids(doc))
    if not ids:
        return 0
    cached = await db[cache.PLACES].find({"_id": {"$in": ids}}).to_list(length=None)
    places = [cache._doc_to_place(d) for d in cached]  # noqa: SLF001 - same package
    if not places:
        return 0
    photos = await photos_for_places(places, db=db, settings=settings)
    if not photos:
        return 0
    for path, result in _results(doc):
        for index, place in enumerate(result.get("places") or []):
            photo = photos.get(place.get("id"))
            if photo and not place.get("photo"):
                await db[TRIPS].update_one(
                    {"_id": trip_id},
                    {"$set": {f"{path}.places.{index}.photo": photo.model_dump(mode="json")}},
                )
    logger.info("photo backfill for %s found %d of %d", trip_id, len(photos), len(ids))
    return len(photos)


async def maybe_backfill(db: AsyncDatabase, doc: dict[str, Any], settings: Settings | None) -> bool:
    """Start-of-work check used when a trip is opened: claim the retry, then run it."""
    if not missing_photo_ids(doc):
        return False
    if not await claim(db, doc["_id"], datetime.now(UTC)):
        return False
    try:
        await backfill(db, doc["_id"], settings)
    except Exception:  # noqa: BLE001 - photos never matter more than the page
        logger.exception("photo backfill failed for %s", doc["_id"])
    return True
