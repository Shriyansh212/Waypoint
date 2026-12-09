"""Trip documents in Mongo: the request, a replayable event log, usage and the final result.

Collection `trips`, one document per trip:
  _id, status, request, created_at, updated_at, events[], usage[], result, error,
  share_id (only while a read-only link exists; unique)
Events are appended with $push, so a page refresh (or a new process) can replay them.
"""

from datetime import datetime
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from app.models.trip import TripEvent
from app.planner.llm import LLMUsage

TRIPS = "trips"


async def create_trip(
    db: AsyncDatabase, trip_id: str, request: dict[str, Any], now: datetime
) -> None:
    await db[TRIPS].replace_one(
        {"_id": trip_id},
        {
            "_id": trip_id,
            "status": "running",
            "request": request,
            "created_at": now,
            "updated_at": now,
            "events": [],
            "usage": [],
            "result": None,
            "error": None,
        },
        upsert=True,
    )


async def append_event(db: AsyncDatabase, trip_id: str, event: TripEvent, now: datetime) -> None:
    await db[TRIPS].update_one(
        {"_id": trip_id},
        {"$push": {"events": event.model_dump(mode="json")}, "$set": {"updated_at": now}},
    )


async def append_usage(db: AsyncDatabase, trip_id: str, usage: LLMUsage) -> None:
    await db[TRIPS].update_one(
        {"_id": trip_id}, {"$push": {"usage": usage.model_dump(mode="json")}}
    )


async def finish_trip(
    db: AsyncDatabase,
    trip_id: str,
    status: str,
    result: dict[str, Any] | None,
    error: str | None,
    now: datetime,
) -> None:
    await db[TRIPS].update_one(
        {"_id": trip_id},
        {"$set": {"status": status, "result": result, "error": error, "updated_at": now}},
    )


async def get_trip(db: AsyncDatabase, trip_id: str) -> dict[str, Any] | None:
    return await db[TRIPS].find_one({"_id": trip_id})


async def mark_interrupted(db: AsyncDatabase, now: datetime) -> int:
    """Trips left "running" by a process that died can never finish; fail them."""
    outcome = await db[TRIPS].update_many(
        {"status": "running"},
        {
            "$set": {
                "status": "failed",
                "error": "The server restarted while this trip was being planned.",
                "updated_at": now,
            }
        },
    )
    return outcome.modified_count


async def ensure_indexes(db: AsyncDatabase) -> None:
    # Sparse: trips that were never shared have no share_id, and must not collide on null.
    await db[TRIPS].create_index("share_id", unique=True, sparse=True)


async def share_trip(db: AsyncDatabase, trip_id: str, new_share_id: str) -> str | None:
    """The trip's share id, creating it if there is none. None if the trip does not exist.

    The write only happens while no share_id exists, so two simultaneous requests end up
    with the same link instead of the second one silently breaking the first.
    """
    await db[TRIPS].update_one(
        {"_id": trip_id, "share_id": {"$exists": False}}, {"$set": {"share_id": new_share_id}}
    )
    doc = await get_trip(db, trip_id)
    return doc.get("share_id") if doc else None


async def unshare_trip(db: AsyncDatabase, trip_id: str) -> None:
    await db[TRIPS].update_one({"_id": trip_id}, {"$unset": {"share_id": ""}})


async def get_trip_by_share_id(db: AsyncDatabase, share_id: str) -> dict[str, Any] | None:
    return await db[TRIPS].find_one({"share_id": share_id})
