import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import model_validator

from app.api.deps import (
    access_flags,
    edit_access,
    owner_access,
    principal,
    remember_anon,
    with_anon_id,
)
from app.api.limits import too_many
from app.api.pdf import pdf_response
from app.graph.state import UserRequest
from app.models.edit import EditRequest, VersionInfo
from app.models.trip import (
    TERMINAL_STATUSES,
    CreateTripResponse,
    ShareResponse,
    TripEvent,
    TripResponse,
)
from app.models.weather import WeatherState
from app.planner.llm import LLMUsage
from app.services.photo_backfill import maybe_backfill, missing_photo_ids
from app.services.ratelimit import QuotaExceeded
from app.services.trip_editor import (
    EditConflict,
    EditInvalid,
    EditRefused,
    EditUnavailable,
)
from app.services.usage import summarize_usage
from app.store import trips

router = APIRouter(prefix="/api/trips")
_BACKFILLS: set[asyncio.Task] = set()  # the loop holds tasks weakly; keep them alive

HEARTBEAT_SECONDS = 15.0


class CreateTripRequest(UserRequest):
    """A trip can only be planned with dates and somewhere to go (a name or a description)."""

    @model_validator(mode="after")
    def _enough_to_start(self) -> "CreateTripRequest":
        if not (self.start_date and self.end_date):
            raise ValueError("start_date and end_date are required")
        if not (self.destination or self.free_text):
            raise ValueError("give a destination, or describe the trip in free_text")
        return self


@router.post("", status_code=202)
async def create_trip(body: CreateTripRequest, request: Request) -> JSONResponse:
    app = request.app
    who = with_anon_id(await principal(request))
    limiter = getattr(app.state, "limiter", None)
    quota = None
    if limiter:  # planning costs Claude calls: a daily allowance per browser
        try:
            quota = await limiter.reserve(who)
        except QuotaExceeded as exc:
            return too_many(exc)
    trip_id = secrets.token_hex(8)
    plain = UserRequest.model_validate(body.model_dump())
    try:
        await trips.create_trip(
            app.state.db,
            trip_id,
            plain.model_dump(mode="json"),
            datetime.now(UTC),
            anon_id=who.anon_id,
        )
    except Exception:
        if limiter:
            await limiter.refund(who)
        raise

    # Hold a reference: the event loop keeps only weak references to tasks.
    async def run_and_refund() -> None:
        await app.state.trip_runner.run(trip_id, plain)
        if limiter:  # a failed plan gave the visitor nothing: do not charge it
            doc = await trips.get_trip(app.state.db, trip_id)
            if doc and doc.get("status") == "failed":
                await limiter.refund(who)

    task = asyncio.create_task(run_and_refund(), name=f"trip-{trip_id}")
    app.state.tasks.add(task)
    task.add_done_callback(app.state.tasks.discard)
    response = JSONResponse(
        CreateTripResponse(id=trip_id, quota=quota).model_dump(mode="json"), status_code=202
    )
    remember_anon(response, request, who)
    return response


async def _reply(request: Request, trip_id: str, group_token: str | None) -> TripResponse:
    """The trip as the caller (who just passed an access check) sees it now."""
    doc = await trips.get_trip(request.app.state.db, trip_id)
    assert doc is not None
    return trip_response(doc, **await access_flags(request, doc, group_token))


def _weather(doc: dict) -> WeatherState | None:
    """The stored rain check. A proposal made for an older plan is stale: the plan was edited
    since, so it is not offered (the page asks for a fresh check)."""
    raw = doc.get("weather")
    if not raw:
        return None
    state = WeatherState.model_validate(raw)
    if state.status == "proposal" and raw.get("rev") != doc.get("rev"):
        return state.model_copy(update={"status": "stale", "proposal": None})
    return state


def trip_response(doc: dict, can_edit: bool = False, can_share: bool = False) -> TripResponse:
    calls = [LLMUsage.model_validate(u) for u in doc.get("usage", [])]
    return TripResponse(
        id=doc["_id"],
        status=doc["status"],
        created_at=doc["created_at"],
        updated_at=doc["updated_at"],
        request=doc["request"],
        result=doc.get("result"),
        usage=summarize_usage(calls) if calls else None,
        usage_calls=calls,
        error=doc.get("error"),
        event_count=len(doc.get("events", [])),
        share_id=doc.get("share_id"),
        editable="rev" in doc,
        version_count=doc.get("version_count", 0),
        pins=doc.get("pins") or {},
        weather=_weather(doc),
        can_edit=can_edit,
        can_share=can_share,
        group_id=doc.get("group_id"),
    )


@router.get("/{trip_id}")
async def get_trip(
    trip_id: str, request: Request, group_token: str | None = Query(default=None)
) -> TripResponse:
    doc = await trips.get_trip(request.app.state.db, trip_id)
    if doc is None:
        raise HTTPException(404, "trip not found")
    app = request.app
    if missing_photo_ids(doc):  # try again in the background; the page asks again shortly
        task = asyncio.create_task(
            maybe_backfill(app.state.db, doc, app.state.settings), name=f"photos-{trip_id}"
        )
        _BACKFILLS.add(task)  # not app.state.tasks: shutdown need not wait for a photo retry
        task.add_done_callback(_BACKFILLS.discard)
    return trip_response(doc, **await access_flags(request, doc, group_token))


@router.patch("/{trip_id}/items")
async def edit_items(
    trip_id: str,
    body: EditRequest,
    request: Request,
    group_token: str | None = Query(default=None),
):
    """Move, remove or pin stops. Only the scheduler and validator run (no LLM). Moves and pins
    are hard constraints. If the plan cannot hold the change, nothing is saved and the 409 body
    lists the problems and fixes to try."""
    app = request.app
    await edit_access(request, trip_id, group_token)  # the owner, or a member of the group
    try:
        await app.state.trip_editor.edit(trip_id, body.operations)
    except LookupError:
        raise HTTPException(404, "trip not found") from None
    except EditRefused as refused:
        return JSONResponse(refused.rejection.model_dump(mode="json"), status_code=409)
    except (EditUnavailable, EditConflict) as exc:
        raise HTTPException(409, str(exc)) from exc
    except EditInvalid as exc:
        raise HTTPException(422, str(exc)) from exc
    return await _reply(request, trip_id, group_token)


@router.post("/{trip_id}/undo")
async def undo_edit(
    trip_id: str, request: Request, group_token: str | None = Query(default=None)
) -> TripResponse:
    """Go back to the plan as it was before the latest edit."""
    app = request.app
    await edit_access(request, trip_id, group_token)
    try:
        await app.state.trip_editor.undo(trip_id)
    except LookupError:
        raise HTTPException(404, "trip not found") from None
    except (EditUnavailable, EditConflict) as exc:
        raise HTTPException(409, str(exc)) from exc
    return await _reply(request, trip_id, group_token)


@router.post("/{trip_id}/weather/check")
async def check_weather(
    trip_id: str,
    request: Request,
    force: bool = False,
    group_token: str | None = Query(default=None),
) -> TripResponse:
    """Look at the forecast for this trip now (reusing a check made in the last few hours unless
    `force`). Called when a trip is opened; a daily job does the same for trips starting soon.
    Only proposes: a swap is applied by the traveller through PATCH /items."""
    app = request.app
    await edit_access(request, trip_id, group_token)
    await app.state.weather.check(trip_id, force=force)
    return await _reply(request, trip_id, group_token)


@router.post("/{trip_id}/weather/dismiss")
async def dismiss_weather(
    trip_id: str, request: Request, group_token: str | None = Query(default=None)
) -> TripResponse:
    """Reject the current swap proposal; the same swap is not offered again for that forecast."""
    app = request.app
    await edit_access(request, trip_id, group_token)
    await app.state.weather.dismiss(trip_id)
    return await _reply(request, trip_id, group_token)


@router.get("/{trip_id}/versions")
async def list_versions(trip_id: str, request: Request) -> list[VersionInfo]:
    """Saved states before each edit, oldest first. Undo restores the last one."""
    try:
        return await request.app.state.trip_editor.versions(trip_id)
    except LookupError:
        raise HTTPException(404, "trip not found") from None


@router.post("/{trip_id}/share")
async def share_trip(trip_id: str, request: Request) -> ShareResponse:
    """Create (or return) the read-only link for a finished trip."""
    db = request.app.state.db
    doc = await owner_access(request, trip_id)
    if doc["status"] not in ("complete", "needs_user_input") or not doc.get("result"):
        raise HTTPException(409, "Only a finished plan can be shared.")
    # 72 random bits: not guessable, and short enough to read out or paste.
    share_id = await trips.share_trip(db, trip_id, secrets.token_urlsafe(9))
    return ShareResponse(share_id=share_id)


@router.delete("/{trip_id}/share", status_code=204)
async def unshare_trip(trip_id: str, request: Request) -> Response:
    """Turn the link off. Anyone who has it gets a 404 from then on."""
    db = request.app.state.db
    await owner_access(request, trip_id)
    await trips.unshare_trip(db, trip_id)
    return Response(status_code=204)


def _sse(event: str, data: dict, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/{trip_id}/events")
async def trip_events(trip_id: str, request: Request, after: int = 0) -> StreamingResponse:
    """Server-Sent Events: every stored event first (replay), then new ones until the trip
    ends. Resume with `Last-Event-ID` (browsers send it on reconnect) or `?after=`."""
    db = request.app.state.db
    if await trips.get_trip(db, trip_id) is None:
        raise HTTPException(404, "trip not found")
    last_id = request.headers.get("last-event-id")
    cursor = int(last_id) if last_id and last_id.isdigit() else after
    poll = getattr(request.app.state, "sse_poll_seconds", 0.4)

    async def stream() -> AsyncIterator[str]:
        nonlocal cursor
        idle = 0.0
        while True:
            doc = await trips.get_trip(db, trip_id)
            if doc is None:
                return
            # Read the status BEFORE the events: the runner writes the last event and only
            # then flips the status, so a terminal status guarantees this read saw them all.
            terminal = doc["status"] in TERMINAL_STATUSES
            for raw in doc.get("events", []):
                if raw["seq"] > cursor:
                    event = TripEvent.model_validate(raw)
                    cursor = event.seq
                    idle = 0.0
                    yield _sse("progress", event.model_dump(), event.seq)
            if terminal:
                yield _sse("end", {"status": doc["status"]})
                return
            if await request.is_disconnected():
                return
            await asyncio.sleep(poll)
            idle += poll
            if idle >= HEARTBEAT_SECONDS:
                idle = 0.0
                yield ": keep-alive\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{trip_id}/pdf")
async def trip_pdf(trip_id: str, request: Request) -> Response:
    """A print layout of the finished plan, cached per plan version."""
    doc = await trips.get_trip(request.app.state.db, trip_id)
    if doc is None:
        raise HTTPException(404, "trip not found")
    return await pdf_response(request, doc)
