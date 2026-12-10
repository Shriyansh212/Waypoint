"""Who is calling, and whether they may change a trip. Used by every endpoint that writes.

There are no accounts. A browser is identified by an httpOnly cookie, set when it plans its first
trip; that browser may change the trips it planned. Members of a group trip may change that trip
too, with their group token.
"""

import secrets
from dataclasses import replace
from urllib.parse import urlparse

from fastapi import HTTPException, Request, Response

from app.services.groups import GroupError
from app.services.principal import Principal
from app.store import trips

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
    return Principal(anon_id=request.cookies.get(ANON_COOKIE), ip=client_ip(request))


def with_anon_id(who: Principal) -> Principal:
    """A caller without a cookie yet gets an id (the caller sets the cookie)."""
    if who.anon_id:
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


def remember_anon(response: Response, request: Request, who: Principal) -> None:
    if who.anon_id and request.cookies.get(ANON_COOKIE) != who.anon_id:
        set_cookie(response, request, ANON_COOKIE, who.anon_id, ANON_DAYS)


def may_edit(doc: dict, who: Principal, member: bool = False) -> bool:
    """The browser that planned the trip may; so may a member of the group it was planned for.
    A trip with no recorded browser can only be read."""
    if member:
        return True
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
    """What the page may offer: `can_edit` (planner, or group member) and `can_share` (planner)."""
    who = await principal(request)
    member = await is_member(request, doc, group_token)
    return {"can_edit": may_edit(doc, who, member), "can_share": may_edit(doc, who, False)}


async def edit_access(request: Request, trip_id: str, group_token: str | None = None) -> dict:
    """The trip, if the caller may change it. 404 for a trip that does not exist, else 403."""
    doc = await trips.get_trip(request.app.state.db, trip_id)
    if doc is None:
        raise HTTPException(404, "trip not found")
    who = await principal(request)
    if may_edit(doc, who, await is_member(request, doc, group_token)):
        return doc
    raise HTTPException(403, "Only the browser that planned this trip can change it.")


async def owner_access(request: Request, trip_id: str) -> dict:
    """Planner-only actions (sharing): group members do not get these."""
    return await edit_access(request, trip_id, None)
