"""Trip documents in Mongo: the request, a replayable event log, usage and the final result.

Collection `trips`, one document per trip:
  _id, status, request, created_at, updated_at, events[], usage[], result, error,
  share_id (only while a read-only link exists; unique)
Editing (Phase 10.2) adds, only to trips planned with editing support:
  plan_data   per-city snapshot an edit re-schedules from (opening hours, travel matrix)
  rev         bumped by every edit and undo; a write only lands if the rev it read is current
  pins        {place_id: "HH:MM"} start times the traveller pinned
  versions[]  the states before each edit, newest last (undo pops one); version_count mirrors it
Events are appended with $push, so a page refresh (or a new process) can replay them.
"""

from datetime import datetime
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from app.models.trip import TripEvent
from app.planner.llm import LLMUsage

TRIPS = "trips"
MAX_VERSIONS = 10  # each holds a full result, so the history is capped
# Large, and only the editor needs them: left out unless asked for.
HEAVY = {"plan_data": 0, "versions": 0}


async def create_trip(
    db: AsyncDatabase,
    trip_id: str,
    request: dict[str, Any],
    now: datetime,
    group_id: str | None = None,
    owner_id: str | None = None,
    anon_id: str | None = None,
) -> None:
    await db[TRIPS].replace_one(
        {"_id": trip_id},
        {
            **({"group_id": group_id} if group_id else {}),  # set for a group trip (Phase 10.5)
            # Phase 10.6: who may change it. A signed-in creator owns it; an anonymous one is
            # remembered by browser cookie until they sign in and claim it.
            **({"owner_id": owner_id} if owner_id else {}),
            **({"anon_id": anon_id} if anon_id and not owner_id else {}),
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
    plan_data: dict[str, Any] | None = None,
) -> None:
    fields: dict[str, Any] = {
        "status": status,
        "result": result,
        "error": error,
        "updated_at": now,
    }
    if plan_data is not None:
        fields["plan_data"] = plan_data  # private: what an edit needs to re-schedule
        fields["rev"] = 0  # bumped by every edit; see replace_plan
    await db[TRIPS].update_one({"_id": trip_id}, {"$set": fields})


async def get_trip(db: AsyncDatabase, trip_id: str, *, full: bool = False) -> dict[str, Any] | None:
    return await db[TRIPS].find_one({"_id": trip_id}, None if full else HEAVY)


async def save_edit(
    db: AsyncDatabase,
    trip_id: str,
    expected_rev: int,
    fields: dict[str, Any],
    previous: dict[str, Any],
    version_count: int,
    now: datetime,
) -> bool:
    """Store an edited plan and push the state it replaces onto versions[]. False when the
    trip changed since it was read (another edit won), in which case nothing is written."""
    outcome = await db[TRIPS].update_one(
        {"_id": trip_id, "rev": expected_rev},
        {
            "$set": {
                **fields,
                "rev": expected_rev + 1,
                "version_count": min(version_count + 1, MAX_VERSIONS),
                "updated_at": now,
            },
            "$push": {"versions": {"$each": [previous], "$slice": -MAX_VERSIONS}},
        },
    )
    return outcome.matched_count == 1


async def save_undo(
    db: AsyncDatabase,
    trip_id: str,
    expected_rev: int,
    fields: dict[str, Any],
    version_count: int,
    now: datetime,
) -> bool:
    """Restore the newest version's fields and pop it. Same rev check as save_edit."""
    outcome = await db[TRIPS].update_one(
        {"_id": trip_id, "rev": expected_rev},
        {
            "$set": {
                **fields,
                "rev": expected_rev + 1,
                "version_count": version_count - 1,
                "updated_at": now,
            },
            "$pop": {"versions": 1},
        },
    )
    return outcome.matched_count == 1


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


async def set_weather(db: AsyncDatabase, trip_id: str, weather: dict[str, Any]) -> None:
    """Store the latest weather check. Touches only `weather`, so it never competes with an edit
    (the check records the plan `rev` it looked at, and a proposal for an older one is stale)."""
    await db[TRIPS].update_one({"_id": trip_id}, {"$set": {"weather": weather}})


async def weather_candidates(db: AsyncDatabase, starts_by: str, ends_after: str) -> list[str]:
    """Ids of editable finished trips whose dates reach into [ends_after, starts_by] (ISO dates):
    they start within the forecast window or are under way."""
    docs = (
        await db[TRIPS]
        .find(
            {
                "rev": {"$exists": True},
                "status": {"$in": ["complete", "needs_user_input"]},
                "request.start_date": {"$lte": starts_by},
                "request.end_date": {"$gte": ends_after},
            },
            {"_id": 1},
        )
        .to_list(length=None)
    )
    return [d["_id"] for d in docs]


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
    return await db[TRIPS].find_one({"share_id": share_id}, HEAVY)
