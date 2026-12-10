"""Accounts: Google sign-in, server-side sessions, and who a request is.

Why Google and not an emailed magic link: a magic link needs a mail provider and a verified
sending domain (sandbox senders only deliver to the account owner, and new domains land in
spam), which this free-tier deployment does not have. Google's button needs one public client
id; the ID token it returns is verified here, so there is nothing to send, store or leak but the
user's Google subject id, email and name.

A session is a random token in an httpOnly cookie. Only its SHA-256 hash is stored, so a copy of
the database cannot be replayed, and logging out deletes the row (a signed stateless cookie
could not be revoked).
"""

import asyncio
import hashlib
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from app.models.account import User

USERS, SESSIONS, TRIPS = "users", "sessions", "trips"


class SignInError(Exception):
    """The credential was not accepted (bad, expired, wrong audience, unverified email)."""


@dataclass(frozen=True)
class Identity:
    sub: str  # Google's stable user id
    email: str
    name: str | None = None


Verifier = Callable[[str], Awaitable[Identity]]


def google_verifier(client_id: str) -> Verifier:
    """Verify a Google ID token: signature against Google's keys, issuer, audience (our client
    id), expiry, and a verified email."""

    def check(credential: str) -> Identity:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token

        try:
            claims = id_token.verify_oauth2_token(credential, google_requests.Request(), client_id)
        except ValueError as exc:
            raise SignInError(str(exc)) from exc
        if not claims.get("email_verified") or not claims.get("email"):
            raise SignInError("Google has not verified this email address.")
        return Identity(claims["sub"], claims["email"], claims.get("name"))

    async def verify(credential: str) -> Identity:
        return await asyncio.to_thread(check, credential)

    return verify


@dataclass(frozen=True)
class Principal:
    """Who is calling: a signed-in user, or an anonymous browser (identified by its cookie)."""

    user: User | None = None
    anon_id: str | None = None
    ip: str = ""

    @property
    def user_id(self) -> str | None:
        return self.user.id if self.user else None


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Accounts:
    def __init__(
        self,
        db: AsyncDatabase,
        verifier: Verifier | None,
        session_days: int = 30,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._verify = verifier
        self._ttl = timedelta(days=session_days)
        self._now = now

    @property
    def enabled(self) -> bool:
        return self._verify is not None

    async def ensure_indexes(self) -> None:
        await self._db[USERS].create_index("google_sub", unique=True)
        await self._db[SESSIONS].create_index("expires_at", expireAfterSeconds=0)
        await self._db[TRIPS].create_index("owner_id", sparse=True)
        await self._db[TRIPS].create_index("anon_id", sparse=True)

    # ---- signing in and out -----------------------------------------------------------------

    async def sign_in(self, credential: str) -> tuple[User, str]:
        """(user, session token). Creates the user on first sign-in."""
        if self._verify is None:
            raise SignInError("Sign-in is not set up on this server.")
        who = await self._verify(credential)
        doc = await self._db[USERS].find_one({"google_sub": who.sub})
        if doc is None:
            doc = {
                "_id": "u" + secrets.token_hex(8),
                "google_sub": who.sub,
                "email": who.email,
                "name": who.name,
                "created_at": self._now(),
            }
            try:
                await self._db[USERS].insert_one(doc)
            except DuplicateKeyError:  # two first sign-ins at once: use the winner's row
                doc = await self._db[USERS].find_one({"google_sub": who.sub})
        else:
            await self._db[USERS].update_one(
                {"_id": doc["_id"]}, {"$set": {"email": who.email, "name": who.name}}
            )
        token = secrets.token_urlsafe(32)
        now = self._now()
        await self._db[SESSIONS].insert_one(
            {
                "_id": _hash(token),
                "user_id": doc["_id"],
                "created_at": now,
                "expires_at": now + self._ttl,
            }
        )
        return User(id=doc["_id"], email=who.email, name=who.name), token

    async def sign_out(self, token: str | None) -> None:
        if token:
            await self._db[SESSIONS].delete_one({"_id": _hash(token)})

    async def user_for(self, token: str | None) -> User | None:
        """The user a session token belongs to, or None (no token, unknown, expired)."""
        if not token:
            return None
        session = await self._db[SESSIONS].find_one({"_id": _hash(token)})
        if session is None or _aware(session["expires_at"]) <= self._now():
            return None
        doc = await self._db[USERS].find_one({"_id": session["user_id"]})
        if doc is None:
            return None
        return User(id=doc["_id"], email=doc["email"], name=doc.get("name"))

    # ---- trips ------------------------------------------------------------------------------

    async def claim_anonymous_trips(self, user_id: str, anon_id: str) -> int:
        """Trips this browser made before signing in become the user's. Only trips nobody owns."""
        outcome = await self._db[TRIPS].update_many(
            {"anon_id": anon_id, "owner_id": {"$exists": False}},
            {"$set": {"owner_id": user_id}, "$unset": {"anon_id": ""}},
        )
        return outcome.modified_count

    async def claim_trip(self, trip_id: str, user_id: str) -> bool:
        """Take a trip nobody owns (planned before accounts existed). True if it is now yours."""
        outcome = await self._db[TRIPS].update_one(
            {
                "_id": trip_id,
                "owner_id": {"$exists": False},
                "anon_id": {"$exists": False},
            },
            {"$set": {"owner_id": user_id}},
        )
        return outcome.matched_count == 1

    async def trips_of(self, user_id: str) -> list[dict]:
        docs = (
            await self._db[TRIPS]
            .find(
                {"owner_id": user_id},
                {"_id": 1, "status": 1, "request": 1, "created_at": 1, "group_id": 1},
            )
            .to_list(length=None)
        )
        return sorted(docs, key=lambda d: d["created_at"], reverse=True)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)
