"""Who is calling, and whether they may change a trip. Used by every endpoint that writes."""

import secrets
from dataclasses import replace
from urllib.parse import urlparse

from fastapi import HTTPException, Request, Response

from app.services.accounts import Principal
from app.services.groups import GroupError
from app.store import trips

SESSION_COOKIE = "wp_session"
ANON_COOKIE = "wp_anon"
ANON_DAYS = 365
CSRF_HEADER = "x-waypoint"


def client_ip(request: Request) -> str:
    """The caller's address. Behind Render's proxy the last X-Forwarded-For entry is the one its
    proxy added (earlier entries are whatever the client claimed), so that is the one trusted."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else ""


async def principal(request: Request) -> Principal:
    accounts = getattr(request.app.state, "accounts", None)
    user = await accounts.user_for(request.cookies.get(SESSION_COOKIE)) if accounts else None
    return Principal(user=user, anon_id=request.cookies.get(ANON_COOKIE), ip=client_ip(request))


def with_anon_id(who: Principal) -> Principal:
    """An anonymous caller without a cookie yet gets an id (the caller sets the cookie)."""
    if who.user or who.anon_id:
        return who
    return replace(who, anon_id=secrets.token_hex(16))


def cookie_samesite(request: Request) -> str:
    settings = request.app.state.settings
    if settings.session_cookie_samesite != "auto":
        return settings.session_cookie_samesite
    if not settings.session_cookie_secure:
        return "lax"  # None is only accepted with Secure
    origin = urlparse(request.headers.get("origin") or "").hostname
    # A page on another host than this API is cross-site (Lax would never be sent back). A page
    # reaching us through its own proxy has our host or its own: None is harmless there too.
    return "none" if origin and origin != request.url.hostname else "lax"


def set_cookie(response: Response, request: Request, name: str, value: str, days: float) -> None:
    settings = request.app.state.settings
    response.set_cookie(
        name,
        value,
        max_age=int(days * 86400),
        httponly=True,  # not readable by page scripts, so XSS cannot steal it
        secure=settings.session_cookie_secure,
        samesite=cookie_samesite(request),
        path="/",
    )


def clear_cookie(response: Response, request: Request, name: str) -> None:
    """Delete a cookie with the attributes it was set with: a browser ignores a deletion that
    does not match (a cross-site SameSite=None cookie needs Secure to be touched at all)."""
    response.delete_cookie(
        name,
        path="/",
        httponly=True,
        secure=request.app.state.settings.session_cookie_secure,
        samesite=cookie_samesite(request),
    )


def remember_anon(response: Response, request: Request, who: Principal) -> None:
    if who.anon_id and request.cookies.get(ANON_COOKIE) != who.anon_id:
        set_cookie(response, request, ANON_COOKIE, who.anon_id, ANON_DAYS)


def may_edit(doc: dict, who: Principal, member: bool = False) -> bool:
    """The owner may; so may a member of the group the trip was planned for. A trip made before
    sign-in belongs to the browser that made it until that browser signs in (then to the user).
    A trip nobody owns (from before accounts) can only be read until someone claims it."""
    if member:
        return True
    if doc.get("owner_id"):
        return who.user_id == doc["owner_id"]
    return bool(doc.get("anon_id")) and who.anon_id == doc["anon_id"]


async def is_member(request: Request, doc: dict, group_token: str | None) -> bool:
    """Is `group_token` a member (or organiser) token of the group this trip was planned for?"""
    group_id = doc.get("group_id")
    service = getattr(request.app.state, "groups", None)
    if not (group_id and group_token and service):
        return False
    try:
        await service.authenticate(group_id, group_token)
    except GroupError:
        return False
    return True


async def can_edit(request: Request, doc: dict, group_token: str | None = None) -> bool:
    who = await principal(request)
    return may_edit(doc, who, await is_member(request, doc, group_token))


async def access_flags(
    request: Request, doc: dict, group_token: str | None = None
) -> dict[str, bool]:
    """What the page may offer: `can_edit` (owner, or group member) and `can_share` (owner)."""
    who = await principal(request)
    member = await is_member(request, doc, group_token)
    return {"can_edit": may_edit(doc, who, member), "can_share": may_edit(doc, who, False)}


async def edit_access(request: Request, trip_id: str, group_token: str | None = None) -> dict:
    """The trip, if the caller may change it. 404 for a trip that does not exist; 401 when the
    trip has an owner and the caller is not signed in (so the page can offer sign-in); else 403."""
    doc = await trips.get_trip(request.app.state.db, trip_id)
    if doc is None:
        raise HTTPException(404, "trip not found")
    who = await principal(request)
    if may_edit(doc, who, await is_member(request, doc, group_token)):
        return doc
    if doc.get("owner_id") and not who.user:
        raise HTTPException(401, "Sign in to change this trip.")
    raise HTTPException(403, "Only the trip's owner can change it.")


async def owner_access(request: Request, trip_id: str) -> dict:
    """Owner-only actions (sharing): group members do not get these."""
    return await edit_access(request, trip_id, None)
