"""Mongo cache for provider data. Every function takes the database explicitly.

Collections
  places        _id = "geoapify:<id>"  -> Place (provenance kept in `fetched_at`)
  place_queries _id = "<city>|<category>|<radius>" -> which place ids a category search
                returned, plus the `limit` it was run with
  cities        _id = normalised city text -> GeocodeResult
  photos        _id = Wikidata id -> Photo or null (a miss is cached too)
  credit_log    one document per credit-spending API call

Freshness is decided by `cached_at` (when we stored the record), not by a Mongo TTL index:
a stale record is refreshed in place rather than deleted. The Place's own `fetched_at` is
provenance only. A mongo TTL index could not refresh, only delete.

Documents are built with model_dump(mode="json") so they are BSON-safe (no `time`
objects); real datetimes are put back for `fetched_at` / `cached_at`.
"""

from datetime import datetime, timedelta
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from app.models.climate import ClimateSummary
from app.models.geo import GeocodeResult, Photo
from app.models.place import Place
from app.tools.credits import CreditEvent

CACHE_TTL = timedelta(days=30)

# Bump when the stored Place shape gains fields, so older cached searches are refetched
# instead of serving places that lack them. v2: added wikipedia and commons_file.
SCHEMA_VERSION = 2

PLACES = "places"
QUERIES = "place_queries"
CITIES = "cities"
PHOTOS = "photos"
CLIMATE = "climate"
CREDIT_LOG = "credit_log"
CLIMATE_TTL = timedelta(days=90)  # ten-year averages barely move


def is_fresh(cached_at: datetime, now: datetime) -> bool:
    return now - cached_at < CACHE_TTL


def city_key(city: str) -> str:
    return " ".join(city.casefold().split())


def query_id(key: str, category: str, radius_m: int) -> str:
    return f"{key}|{category}|{radius_m}"


# ---- places -------------------------------------------------------------------------


def _place_to_doc(place: Place) -> dict[str, Any]:
    doc = place.model_dump(mode="json")
    doc["_id"] = doc.pop("id")
    doc["fetched_at"] = place.fetched_at
    return doc


def _doc_to_place(doc: dict[str, Any]) -> Place:
    data = dict(doc)
    data["id"] = data.pop("_id")
    return Place.model_validate(data)


async def upsert_places(db: AsyncDatabase, places: list[Place]) -> None:
    for place in places:
        doc = _place_to_doc(place)
        await db[PLACES].replace_one({"_id": doc["_id"]}, doc, upsert=True)


async def get_places(db: AsyncDatabase, ids: list[str]) -> list[Place] | None:
    """Places in the order of `ids`, or None if any is missing (treat as a cache miss)."""
    if not ids:
        return []
    docs = await db[PLACES].find({"_id": {"$in": ids}}).to_list(length=None)
    by_id = {doc["_id"]: doc for doc in docs}
    if any(i not in by_id for i in ids):
        return None
    return [_doc_to_place(by_id[i]) for i in ids]


# ---- category searches ----------------------------------------------------------------


async def get_query(db: AsyncDatabase, qid: str) -> dict[str, Any] | None:
    return await db[QUERIES].find_one({"_id": qid})


async def put_query(
    db: AsyncDatabase,
    qid: str,
    *,
    city: str,
    category: str,
    radius_m: int,
    limit: int,
    place_ids: list[str],
    cached_at: datetime,
) -> None:
    doc = {
        "_id": qid,
        "city_key": city,
        "category": category,
        "radius_m": radius_m,
        "limit": limit,
        "place_ids": place_ids,
        "cached_at": cached_at,
        "schema": SCHEMA_VERSION,
    }
    await db[QUERIES].replace_one({"_id": qid}, doc, upsert=True)


# ---- cities ---------------------------------------------------------------------------


async def get_city(db: AsyncDatabase, key: str, now: datetime) -> GeocodeResult | None:
    doc = await db[CITIES].find_one({"_id": key})
    if doc is None or not is_fresh(doc["cached_at"], now):
        return None
    return GeocodeResult.model_validate(doc["result"])


async def put_city(db: AsyncDatabase, key: str, result: GeocodeResult, cached_at: datetime) -> None:
    doc = {"_id": key, "result": result.model_dump(mode="json"), "cached_at": cached_at}
    await db[CITIES].replace_one({"_id": key}, doc, upsert=True)


# ---- climate ---------------------------------------------------------------------------


def climate_key(lat: float, lon: float) -> str:
    """One entry per 0.1 degree (about 11 km): it holds all twelve months."""
    return f"{lat:.1f},{lon:.1f}"


async def get_climate(db: AsyncDatabase, key: str, now: datetime) -> ClimateSummary | None:
    doc = await db[CLIMATE].find_one({"_id": key})
    if doc is None or now - doc["cached_at"] >= CLIMATE_TTL:
        return None
    return ClimateSummary.model_validate(doc["summary"])


async def put_climate(
    db: AsyncDatabase, key: str, summary: ClimateSummary, cached_at: datetime
) -> None:
    doc = {"_id": key, "summary": summary.model_dump(mode="json"), "cached_at": cached_at}
    await db[CLIMATE].replace_one({"_id": key}, doc, upsert=True)


# ---- photos ---------------------------------------------------------------------------


async def get_photo(db: AsyncDatabase, qid: str, now: datetime) -> tuple[bool, Photo | None]:
    """(found_in_cache, photo). A cached 'no photo' is (True, None)."""
    doc = await db[PHOTOS].find_one({"_id": qid})
    if doc is None or not is_fresh(doc["cached_at"], now):
        return False, None
    return True, Photo.model_validate(doc["photo"]) if doc["photo"] else None


async def put_photo(db: AsyncDatabase, qid: str, photo: Photo | None, cached_at: datetime) -> None:
    doc = {
        "_id": qid,
        "photo": photo.model_dump(mode="json") if photo else None,
        "cached_at": cached_at,
    }
    await db[PHOTOS].replace_one({"_id": qid}, doc, upsert=True)


# ---- credit log -----------------------------------------------------------------------


async def log_credits(db: AsyncDatabase, events: list[CreditEvent]) -> None:
    """Persist credit events; sum them by trip_id to report cost per trip."""
    if not events:
        return
    docs = []
    for event in events:
        doc = event.model_dump(mode="json")
        doc["at"] = event.at
        docs.append(doc)
    await db[CREDIT_LOG].insert_many(docs)
