"""Group documents in Mongo (collection `groups`), one per group trip.

  _id, rev, created_at, updated_at, status, base{destination,start_date,end_date,pace,free_text},
  members[], invite_nonce, trip_id, ballots[], fairness_error, error, events[]

Every change is a read-modify-write guarded by `rev`: the write only lands if nobody else wrote
since the read, and it is retried on the new state otherwise. The change also appends its events
in the same write, numbering them from `rev`, so event ids strictly increase
(the SSE stream resumes from them, like the trip events do).
"""

import copy
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

GROUPS = "groups"
MAX_EVENTS = 300
ATTEMPTS = 8

Event = dict[str, Any]
Change = Callable[[dict[str, Any]], list[Event] | None]


class Conflict(Exception):
    """Too many simultaneous writers: nothing was saved."""


async def create(db: AsyncDatabase, doc: dict[str, Any]) -> None:
    await db[GROUPS].replace_one({"_id": doc["_id"]}, {**doc, "rev": 0, "events": []}, upsert=True)


async def get(db: AsyncDatabase, group_id: str) -> dict[str, Any] | None:
    return await db[GROUPS].find_one({"_id": group_id})


async def change(db: AsyncDatabase, group_id: str, apply: Change) -> dict[str, Any]:
    """Run `apply(doc)` on the stored group and save what it changed.

    `apply` edits the dict in place and returns the events to record (or None). It may raise to
    abort; nothing is written then. Returns the saved document. Raises LookupError if the group
    does not exist and Conflict if it kept changing under us."""
    for _ in range(ATTEMPTS):
        doc = await get(db, group_id)
        if doc is None:
            raise LookupError("group not found")
        rev = doc["rev"]
        before = copy.deepcopy({k: v for k, v in doc.items() if k not in ("events", "rev")})
        events = apply(doc) or []
        now = datetime.now(UTC)
        fields = {k: v for k, v in doc.items() if k not in ("events", "rev", "_id")}
        stamped = [
            {"seq": rev + 1 + i, "at": now.isoformat(), **event} for i, event in enumerate(events)
        ]
        if not stamped and {k: v for k, v in doc.items() if k not in ("events", "rev")} == before:
            return doc  # nothing changed: no write, no rev bump
        update: dict[str, Any] = {
            "$set": {**fields, "rev": rev + max(1, len(stamped)), "updated_at": now}
        }
        if stamped:
            update["$push"] = {"events": {"$each": stamped, "$slice": -MAX_EVENTS}}
        landed = await db[GROUPS].update_one({"_id": group_id, "rev": rev}, update)
        if landed.matched_count == 1:
            doc["rev"] = rev + max(1, len(stamped))
            return doc
    raise Conflict("The group is busy; try again.")
