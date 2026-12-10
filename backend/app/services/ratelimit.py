"""A daily allowance of trip generations, to protect the Claude bill.

One generation = planning a trip, or planning a group's trip. Counts live in Mongo, one small
document per key per UTC day, taken with a single conditional `$inc` so two simultaneous
requests cannot both take the last one. Signed-in users are counted by account; anonymous
visitors by their browser cookie and also by address (so clearing cookies does not help).
Documents expire by themselves (TTL index).
"""

from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta

from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from app.models.account import Quota
from app.services.accounts import Principal

QUOTAS = "quotas"


class QuotaExceeded(Exception):
    def __init__(self, quota: Quota, retry_after: int) -> None:
        super().__init__("daily limit reached")
        self.quota = quota
        self.retry_after = max(retry_after, 1)  # seconds until the allowance resets


class GenerationLimiter:
    def __init__(
        self,
        db: AsyncDatabase,
        per_user: int,
        per_anon: int,
        per_ip: int,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._per_user, self._per_anon, self._per_ip = per_user, per_anon, per_ip
        self._now = now

    async def ensure_indexes(self) -> None:
        await self._db[QUOTAS].create_index("expire_at", expireAfterSeconds=0)

    def _day(self) -> tuple[str, datetime]:
        now = self._now()
        today = now.date()
        resets = datetime.combine(today + timedelta(days=1), time.min, tzinfo=UTC)
        return today.isoformat(), resets

    def _keys(self, who: Principal, peeking: bool = False) -> list[tuple[str, int]]:
        """(key, limit) pairs that all have to have room; the first is the one shown."""
        if who.user_id:
            return [(f"u:{who.user_id}", self._per_user)]
        keys = []
        if who.anon_id:
            keys.append((f"a:{who.anon_id}", self._per_anon))
        elif peeking:  # no cookie yet: the first generation gives them one with a fresh allowance
            keys.append(("a:new", self._per_anon))
        if who.ip:
            keys.append((f"i:{who.ip}", self._per_ip))
        return keys or [("a:none", self._per_anon)]

    async def _used(self, key: str, day: str) -> int:
        doc = await self._db[QUOTAS].find_one({"_id": f"{key}:{day}"})
        return doc["count"] if doc else 0

    async def peek(self, who: Principal) -> Quota:
        """What is left now, without using any. For anonymous visitors, whichever of the cookie
        and address allowances is lower."""
        day, resets = self._day()
        left = []
        for key, limit in self._keys(who, peeking=True):
            left.append((limit - await self._used(key, day), limit, await self._used(key, day)))
        remaining, limit, used = min(left)
        return Quota(limit=limit, used=used, remaining=max(remaining, 0), resets_at=resets)

    async def _take(self, key: str, limit: int, day: str, resets: datetime) -> bool:
        if limit <= 0:
            return False
        ident = f"{key}:{day}"
        hit = await self._db[QUOTAS].update_one(
            {"_id": ident, "count": {"$lt": limit}}, {"$inc": {"count": 1}}
        )
        if hit.matched_count:
            return True
        try:
            await self._db[QUOTAS].insert_one(
                {"_id": ident, "count": 1, "expire_at": resets + timedelta(days=1)}
            )
            return True
        except DuplicateKeyError:  # the document exists, and is at the limit
            return False

    async def reserve(self, who: Principal) -> Quota:
        """Use one generation, or raise QuotaExceeded. Returns what is left afterwards."""
        day, resets = self._day()
        taken: list[str] = []
        for key, limit in self._keys(who):
            if await self._take(key, limit, day, resets):
                taken.append(key)
                continue
            for earlier in taken:  # all or nothing
                await self._give_back(earlier, day)
            raise QuotaExceeded(await self.peek(who), int((resets - self._now()).total_seconds()))
        return await self.peek(who)

    async def _give_back(self, key: str, day: str) -> None:
        await self._db[QUOTAS].update_one(
            {"_id": f"{key}:{day}", "count": {"$gt": 0}}, {"$inc": {"count": -1}}
        )

    async def refund(self, who: Principal) -> None:
        """Give back one generation that produced nothing (the request was refused after all)."""
        day, _ = self._day()
        for key, _limit in self._keys(who):
            await self._give_back(key, day)
