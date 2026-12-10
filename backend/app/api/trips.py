import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import model_validator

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
from app.services.trip_editor import (
    EditConflict,
    EditInvalid,
    EditRefused,
    EditUnavailable,
)
from app.services.usage import summarize_usage
from app.store import trips

router = APIRouter(prefix="/api/trips")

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
    trip_id = secrets.token_hex(8)
    plain = UserRequest.model_validate(body.model_dump())
    await trips.create_trip(app.state.db, trip_id, plain.model_dump(mode="json"), datetime.now(UTC))

    # Hold a reference: the event loop keeps only weak references to tasks.
    task = asyncio.create_task(app.state.trip_runner.run(trip_id, plain), name=f"trip-{trip_id}")
    app.state.tasks.add(task)
    task.add_done_callback(app.state.tasks.discard)
    return JSONResponse(CreateTripResponse(id=trip_id).model_dump(), status_code=202)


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


def trip_response(doc: dict) -> TripResponse:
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
    )


@router.get("/{trip_id}")
async def get_trip(trip_id: str, request: Request) -> TripResponse:
    doc = await trips.get_trip(request.app.state.db, trip_id)
    if doc is None:
        raise HTTPException(404, "trip not found")
    return trip_response(doc)


@router.patch("/{trip_id}/items")
async def edit_items(trip_id: str, body: EditRequest, request: Request):
    """Move, remove or pin stops. Only the scheduler and validator run (no LLM). Moves and pins
    are hard constraints. If the plan cannot hold the change, nothing is saved and the 409 body
    lists the problems and fixes to try."""
    app = request.app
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
    return trip_response(await trips.get_trip(app.state.db, trip_id))  # type: ignore[arg-type]


@router.post("/{trip_id}/undo")
async def undo_edit(trip_id: str, request: Request) -> TripResponse:
    """Go back to the plan as it was before the latest edit."""
    app = request.app
    try:
        await app.state.trip_editor.undo(trip_id)
    except LookupError:
        raise HTTPException(404, "trip not found") from None
    except (EditUnavailable, EditConflict) as exc:
        raise HTTPException(409, str(exc)) from exc
    return trip_response(await trips.get_trip(app.state.db, trip_id))  # type: ignore[arg-type]


@router.post("/{trip_id}/weather/check")
async def check_weather(trip_id: str, request: Request, force: bool = False) -> TripResponse:
    """Look at the forecast for this trip now (reusing a check made in the last few hours unless
    `force`). Called when a trip is opened; a daily job does the same for trips starting soon.
    Only proposes: a swap is applied by the traveller through PATCH /items."""
    app = request.app
    if await trips.get_trip(app.state.db, trip_id) is None:
        raise HTTPException(404, "trip not found")
    await app.state.weather.check(trip_id, force=force)
    return trip_response(await trips.get_trip(app.state.db, trip_id))  # type: ignore[arg-type]


@router.post("/{trip_id}/weather/dismiss")
async def dismiss_weather(trip_id: str, request: Request) -> TripResponse:
    """Reject the current swap proposal; the same swap is not offered again for that forecast."""
    app = request.app
    if await trips.get_trip(app.state.db, trip_id) is None:
        raise HTTPException(404, "trip not found")
    await app.state.weather.dismiss(trip_id)
    return trip_response(await trips.get_trip(app.state.db, trip_id))  # type: ignore[arg-type]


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
    doc = await trips.get_trip(db, trip_id)
    if doc is None:
        raise HTTPException(404, "trip not found")
    if doc["status"] not in ("complete", "needs_user_input") or not doc.get("result"):
        raise HTTPException(409, "Only a finished plan can be shared.")
    # 72 random bits: not guessable, and short enough to read out or paste.
    share_id = await trips.share_trip(db, trip_id, secrets.token_urlsafe(9))
    return ShareResponse(share_id=share_id)


@router.delete("/{trip_id}/share", status_code=204)
async def unshare_trip(trip_id: str, request: Request) -> Response:
    """Turn the link off. Anyone who has it gets a 404 from then on."""
    db = request.app.state.db
    if await trips.get_trip(db, trip_id) is None:
        raise HTTPException(404, "trip not found")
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
