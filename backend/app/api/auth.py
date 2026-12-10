"""Sign-in (Google), sign-out, who am I, My trips."""

from dataclasses import replace

from fastapi import APIRouter, HTTPException, Request, Response

from app.api.deps import (
    ANON_COOKIE,
    SESSION_COOKIE,
    clear_cookie,
    principal,
    set_cookie,
)
from app.models.account import AuthConfig, GoogleLogin, Me, TripListItem
from app.services.accounts import SignInError

router = APIRouter(prefix="/api")


def _accounts(request: Request):
    accounts = getattr(request.app.state, "accounts", None)
    if accounts is None or not accounts.enabled:
        raise HTTPException(503, "Sign-in is not set up on this server.")
    return accounts


@router.get("/auth/config")
async def auth_config(request: Request) -> AuthConfig:
    """What the page needs to show Google's button. None means sign-in is off here."""
    accounts = getattr(request.app.state, "accounts", None)
    client_id = request.app.state.settings.google_client_id
    return AuthConfig(google_client_id=client_id if accounts and accounts.enabled else None)


@router.post("/auth/google")
async def google_sign_in(body: GoogleLogin, request: Request, response: Response) -> Me:
    """Exchange a Google ID token for a session cookie. Trips this browser planned before
    signing in are claimed by the account."""
    accounts = _accounts(request)
    try:
        user, token = await accounts.sign_in(body.credential)
    except SignInError:
        raise HTTPException(401, "Google sign-in could not be verified. Try again.") from None
    settings = request.app.state.settings
    set_cookie(response, request, SESSION_COOKIE, token, settings.session_days)
    anon = request.cookies.get(ANON_COOKIE)
    if anon:
        await accounts.claim_anonymous_trips(user.id, anon)
        clear_cookie(response, request, ANON_COOKIE)
    return await _me(request, user_override=user)


@router.post("/auth/logout", status_code=204)
async def sign_out(request: Request, response: Response) -> Response:
    accounts = getattr(request.app.state, "accounts", None)
    if accounts:
        await accounts.sign_out(request.cookies.get(SESSION_COOKIE))
    out = Response(status_code=204)
    clear_cookie(out, request, SESSION_COOKIE)
    return out


async def _me(request: Request, user_override=None) -> Me:
    who = await principal(request)
    if user_override is not None:
        who = replace(who, user=user_override, anon_id=None)
    limiter = getattr(request.app.state, "limiter", None)
    accounts = getattr(request.app.state, "accounts", None)
    quota = await limiter.peek(who) if limiter else None
    return Me(user=who.user, quota=quota, sign_in=bool(accounts and accounts.enabled))


@router.get("/me")
async def me(request: Request) -> Me:
    """The signed-in user (or null) and how many generations are left today."""
    return await _me(request)


@router.get("/me/trips")
async def my_trips(request: Request) -> list[TripListItem]:
    who = await principal(request)
    if not who.user:
        raise HTTPException(401, "Sign in to see your trips.")
    docs = await request.app.state.accounts.trips_of(who.user.id)
    return [
        TripListItem(
            id=d["_id"],
            status=d["status"],
            destination=(d.get("request") or {}).get("destination"),
            start_date=(d.get("request") or {}).get("start_date"),
            end_date=(d.get("request") or {}).get("end_date"),
            created_at=d["created_at"],
            group_id=d.get("group_id"),
        )
        for d in docs
    ]
