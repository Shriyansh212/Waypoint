"""Group trips (Phase 10.5). Every call carries a signed token in `?token=` (members have no
accounts); see services/group_token.py. The tokens are bearer secrets, like the trip id."""

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import principal, remember_anon, with_anon_id
from app.api.limits import too_many
from app.models.group import (
    CreateGroupRequest,
    CreateGroupResponse,
    GroupView,
    JoinRequest,
    JoinResponse,
    MemberProfile,
    PlanResponse,
    VoteRequest,
)
from app.services.groups import GroupError, GroupService
from app.services.ratelimit import QuotaExceeded

router = APIRouter(prefix="/api/groups")

HEARTBEAT_SECONDS = 15.0
STREAM_SECONDS = 300.0  # then the browser's EventSource reconnects with Last-Event-ID


def _service(request: Request) -> GroupService:
    return request.app.state.groups


async def _run(call):
    try:
        return await call
    except GroupError as exc:
        raise HTTPException(exc.status, exc.message) from exc


@router.post("", status_code=201)
async def create_group(body: CreateGroupRequest, request: Request) -> CreateGroupResponse:
    """Start a group trip. You become its organiser; share the invite token (as a link)."""
    return await _run(_service(request).create(body))


@router.post("/join")
async def join_group(body: JoinRequest, request: Request) -> JoinResponse:
    """Join with an invite token and a name. Keep the member token that comes back."""
    return await _run(_service(request).join(body.token, body.name))


@router.get("/{group_id}")
async def get_group(group_id: str, request: Request, token: str = Query()) -> GroupView:
    return await _run(_service(request).view(group_id, token))


@router.post("/{group_id}/profile")
async def submit_profile(
    group_id: str, body: MemberProfile, request: Request, token: str = Query()
) -> GroupView:
    """Submit (or change) your budget range, weighted interests, must-dos and dealbreakers."""
    return await _run(_service(request).submit(group_id, token, body))


@router.post("/{group_id}/plan", status_code=202, response_model=PlanResponse)
async def plan_group(
    group_id: str, request: Request, response: Response, token: str = Query()
) -> PlanResponse | JSONResponse:
    """Organiser only: merge the profiles submitted so far and plan the trip. Costs one of the
    organiser's daily generations (given back if the plan could not be started)."""
    service = _service(request)
    await _run(service.authenticate(group_id, token))  # a stranger must not spend an allowance
    who = with_anon_id(await principal(request))
    limiter = getattr(request.app.state, "limiter", None)
    quota = None
    if limiter:
        try:
            quota = await limiter.reserve(who)
        except QuotaExceeded as exc:
            return too_many(exc)
    try:
        trip_id = await _run(service.plan(group_id, token, owner=who))
    except Exception:
        if limiter:
            await limiter.refund(who)
        raise
    remember_anon(response, request, who)
    return PlanResponse(trip_id=trip_id, quota=quota)


@router.post("/{group_id}/ballots/{ballot_id}/vote")
async def vote(
    group_id: str, ballot_id: str, body: VoteRequest, request: Request, token: str = Query()
) -> GroupView:
    """Vote for one of the options of a contested stop (change it any time until it closes)."""
    return await _run(_service(request).vote(group_id, token, ballot_id, body.place_id))


@router.post("/{group_id}/votes/close")
async def close_votes(group_id: str, request: Request, token: str = Query()) -> GroupView:
    """Organiser only: close every open ballot now and apply the winners."""
    return await _run(_service(request).close_votes(group_id, token))


@router.post("/{group_id}/invite/rotate")
async def rotate_invite(group_id: str, request: Request, token: str = Query()) -> dict[str, str]:
    """Organiser only: make a new invite link; the old one stops working."""
    return {"invite_token": await _run(_service(request).rotate_invite(group_id, token))}


def _sse(event: str, data: dict, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/{group_id}/events")
async def group_events(
    group_id: str,
    request: Request,
    token: str = Query(),
    after: int = 0,
    seconds: float = Query(default=STREAM_SECONDS, ge=0, le=3600),
) -> StreamingResponse:
    """Server-Sent Events for a group: joins, submissions, votes, planning and applied votes.
    Stored events after `Last-Event-ID` (or `?after=`) come first, then new ones as they happen.
    Each event is a hint to re-fetch the group. The stream ends after `seconds` (default five
    minutes); EventSource reconnects by itself and resumes from the last id."""
    service = _service(request)
    await _run(service.authenticate(group_id, token))
    last_id = request.headers.get("last-event-id")
    cursor = int(last_id) if last_id and last_id.isdigit() else after
    poll = getattr(request.app.state, "sse_poll_seconds", 1.0)

    async def stream() -> AsyncIterator[str]:
        nonlocal cursor
        waited = idle = 0.0
        while waited <= seconds:
            fresh, _ = await service.events(group_id, cursor)
            for event in fresh:
                cursor = event["seq"]
                idle = 0.0
                yield _sse(event["kind"], event, event["seq"])
            if await request.is_disconnected():
                return
            await asyncio.sleep(poll)
            waited += poll
            idle += poll
            if idle >= HEARTBEAT_SECONDS:
                idle = 0.0
                yield ": keep-alive\n\n"
        yield _sse("end", {"reason": "reconnect"})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
