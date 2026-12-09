"""POST /api/trips/{id}/chat: a streamed answer about one trip."""

from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.chat.agent import run_chat, sse
from app.chat.schemas import ChatRequest
from app.chat.tools import ToolContext
from app.store import trips

router = APIRouter(prefix="/api/trips")


@router.post("/{trip_id}/chat")
async def chat(trip_id: str, body: ChatRequest, request: Request) -> StreamingResponse:
    """Server-Sent Events: `tool` (progress), `delta` (answer text), `sources`, then `done`.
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
    )

    async def stream() -> AsyncIterator[str]:
        async for event in run_chat(services.llm_factory(), ctx, body.message, body.history):
            yield sse(event)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
