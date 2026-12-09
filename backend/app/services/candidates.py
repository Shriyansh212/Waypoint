import asyncio
import logging
from datetime import UTC, datetime
from typing import Literal

import httpx
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings
from app.data.interests import INTEREST_CATEGORIES
from app.models.geo import GeocodeResult
from app.models.place import Place
from app.store import cache
from app.tools._http import client_scope, resolve_settings
from app.tools.credits import CreditLedger
from app.tools.geoapify import geocode, search_places

logger = logging.getLogger("waypoint.candidates")

CacheStatus = Literal["hit", "miss"]


class CandidateSet(BaseModel):
    city: GeocodeResult
    places: list[Place]  # de-duplicated, first-seen order
    by_interest: dict[str, list[str]]  # interest -> place ids, most relevant first
    city_cache: CacheStatus
    category_cache: dict[str, CacheStatus]
    credits: CreditLedger


async def find_candidates(
    city: str,
    interests: list[str],
    *,
    db: AsyncDatabase,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
    per_category_limit: int = 30,
    radius_m: int = 5000,
    trip_id: str | None = None,
    now: datetime | None = None,
) -> CandidateSet:
    """Candidate places for a city, cache first.

    Geoapify is called only for what the cache lacks: the city geocode and any category
    that was never searched, was searched with a smaller limit or radius, or is older than
    30 days. Credits spent are logged and persisted under `trip_id`.
    """
    if not interests:
        raise ValueError("interests must not be empty")
    unknown = [i for i in interests if i not in INTEREST_CATEGORIES]
    if unknown:
        valid = ", ".join(sorted(INTEREST_CATEGORIES))
        raise ValueError(f"unknown interests {unknown}; valid interests: {valid}")

    now = now or datetime.now(UTC)
    settings = resolve_settings(settings)
    ledger = CreditLedger(trip_id=trip_id)
    key = cache.city_key(city)

    # Preserve order, and search a category shared by two interests only once.
    categories = list(dict.fromkeys(c for i in interests for c in INTEREST_CATEGORIES[i]))

    async with client_scope(client, settings) as http:
        resolved = await cache.get_city(db, key, now)
        city_status: CacheStatus = "hit"
        if resolved is None:
            city_status = "miss"
            resolved = await geocode(city, client=http, settings=settings, ledger=ledger)
            await cache.put_city(db, key, resolved, now)

        async def load(category: str) -> tuple[str, CacheStatus, list[Place]]:
            qid = cache.query_id(key, category, radius_m)
            record = await cache.get_query(db, qid)
            if (
                record
                and record.get("schema") == cache.SCHEMA_VERSION
                and cache.is_fresh(record["cached_at"], now)
                and record["limit"] >= per_category_limit
            ):
                cached = await cache.get_places(db, record["place_ids"][:per_category_limit])
                if cached is not None:
                    return category, "hit", cached
            found = await search_places(
                resolved.lat,
                resolved.lon,
                [category],
                per_category_limit,
                radius_m=radius_m,
                client=http,
                settings=settings,
                ledger=ledger,
            )
            await cache.upsert_places(db, found)
            await cache.put_query(
                db,
                qid,
                city=key,
                category=category,
                radius_m=radius_m,
                limit=per_category_limit,
                place_ids=[p.id for p in found],
                cached_at=now,
            )
            return category, "miss", found

        loaded = await asyncio.gather(*(load(c) for c in categories))

    by_category = {category: places for category, _, places in loaded}
    category_status = {category: status for category, status, _ in loaded}

    seen: dict[str, Place] = {}
    by_interest: dict[str, list[str]] = {}
    for interest in interests:
        ids = by_interest.setdefault(interest, [])
        for category in INTEREST_CATEGORIES[interest]:
            for place in by_category[category]:
                seen.setdefault(place.id, place)
                if place.id not in ids:
                    ids.append(place.id)

    await cache.log_credits(db, ledger.events)
    logger.info(
        "find_candidates city=%r trip=%s city_cache=%s categories=%s credits=%s",
        city,
        trip_id,
        city_status,
        category_status,
        ledger.total,
    )
    return CandidateSet(
        city=resolved,
        places=list(seen.values()),
        by_interest=by_interest,
        city_cache=city_status,
        category_cache=category_status,
        credits=ledger,
    )
