"""POST /api/trips/{id}/chat: a streamed answer about one trip."""

from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.chat.agent import NOT_CONFIGURED_MESSAGE, run_chat, sse
from app.chat.schemas import ChatRequest
from app.chat.tools import ToolContext
from app.store import trips
from app.tools._http import MissingApiKeyError

router = APIRouter(prefix="/api/trips")


@router.post("/{trip_id}/chat")
async def chat(trip_id: str, body: ChatRequest, request: Request) -> StreamingResponse:
    """Server-Sent Events: `tool` (progress), `delta` (answer text), `proposal` (only when a
    change was checked and works: its operations, for the Apply button), `sources`, `done`.
    The browser sends the last few turns in `history`; nothing about the chat is stored."""
    app = request.app
    doc = await trips.get_trip(app.state.db, trip_id)
    if doc is None:
        raise HTTPException(404, "trip not found")
    if not doc.get("result"):
        raise HTTPException(409, "Chat is available once the plan is ready.")
    services = app.state.chat
    if not services.allow(trip_id):
        raise HTTPException(429, "You have asked a lot of questions. Try again in a few minutes.")

    ctx = ToolContext(
        request=doc["request"],
        result=doc["result"],
        sections=services.sections,
        forecast=services.forecast,
        today=services.today(),
        # Both only look: nothing is applied from chat. Applying is a button that calls
        # PATCH /items with the operations of the proposal.
        preview=lambda ops: app.state.trip_editor.preview(trip_id, ops),
        find_places=services.find_places,
    )

    async def stream() -> AsyncIterator[str]:
        try:
            llm = services.llm_factory()
        except MissingApiKeyError:  # say so in the chat panel, not as a broken stream
            yield sse({"event": "error", "data": {"message": NOT_CONFIGURED_MESSAGE}})
            return
        async for event in run_chat(llm, ctx, body.message, body.history):
            yield sse(event)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
