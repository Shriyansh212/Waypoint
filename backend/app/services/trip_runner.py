"""Runs one trip in the background: graph -> stored events, usage and result."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings
from app.graph import GraphDeps, UserRequest, build_graph, default_tools, run_trip
from app.graph.deps import Emit
from app.models.trip import TripEvent
from app.planner.llm import LLMUsage, UsageSink, create_llm_client
from app.services.trip_result import build_result
from app.services.usage import summarize_usage
from app.store import trips

logger = logging.getLogger("waypoint.trips")

DepsFactory = Callable[[str, Emit, UsageSink], GraphDeps]


def default_deps_factory(db: AsyncDatabase, settings: Settings) -> DepsFactory:
    def make(trip_id: str, emit: Emit, on_usage: UsageSink) -> GraphDeps:
        return GraphDeps(
            llm=create_llm_client(settings, on_usage=on_usage),
            tools=default_tools(db, settings=settings, trip_id=trip_id),
            emit=emit,
        )

    return make


class TripRunner:
    def __init__(
        self, db: AsyncDatabase, settings: Settings, deps_factory: DepsFactory | None = None
    ) -> None:
        self._db = db
        self._make_deps = deps_factory or default_deps_factory(db, settings)

    async def run(self, trip_id: str, request: UserRequest) -> None:
        usage_calls: list[LLMUsage] = []
        seq = 0
        # Parallel nodes emit concurrently. The lock makes "take the next seq" and "store it"
        # one step, so events reach Mongo in seq order; a reader that resumes from the last
        # seq it saw would otherwise skip an event that was written late.
        emit_lock = asyncio.Lock()

        async def emit(node: str, phase: str, message: str) -> None:
            nonlocal seq
            async with emit_lock:
                seq += 1
                now = datetime.now(UTC)
                event = TripEvent(
                    seq=seq,
                    node=node,
                    phase=phase,  # type: ignore[arg-type]
                    message=message,
                    at=now.isoformat(),
                )
                await trips.append_event(self._db, trip_id, event, now)

        async def on_usage(usage: LLMUsage) -> None:
            usage_calls.append(usage)
            logger.info(
                "llm_usage trip=%s node=%s model=%s in=%d out=%d cache_read=%d "
                "cache_create=%d cost_usd=%s (%s) ms=%s",
                trip_id,
                usage.node,
                usage.model,
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_read_tokens,
                usage.cache_creation_tokens,
                usage.cost_usd,
                usage.cost_source,
                usage.duration_ms,
            )
            await trips.append_usage(self._db, trip_id, usage)

        status, result, error = "failed", None, None
        try:
            deps = self._make_deps(trip_id, emit, on_usage)
            state = await run_trip(build_graph(deps), request)
            result = build_result(state).model_dump(mode="json")
            status = state.status
            final = {
                "complete": "Your trip is ready",
                "needs_user_input": "The plan needs your attention",
                "failed": "Planning failed",
            }[status]
        except asyncio.CancelledError:
            error, final = "Planning was cancelled.", "Planning was cancelled"
            await self._finish(trip_id, emit, usage_calls, status, result, error, final, "error")
            raise
        except Exception:
            # Internals stay in the log; the client gets a generic message.
            logger.exception("trip %s crashed", trip_id)
            error, final = "Planning failed unexpectedly.", "Planning failed"
        await self._finish(
            trip_id,
            emit,
            usage_calls,
            status,
            result,
            error,
            final,
            "done" if status == "complete" else "error" if status == "failed" else "warning",
        )

    async def _finish(self, trip_id, emit, usage_calls, status, result, error, final, phase):
        summary = summarize_usage(usage_calls)
        cost = f", about ${summary.cost_usd:.2f}" if summary.cost_usd is not None else ""
        tokens = summary.input_tokens + summary.output_tokens
        detail = (
            f" ({summary.calls} Claude calls, {tokens:,} tokens{cost})" if summary.calls else ""
        )
        # The last event is written before the status flips, so a client that sees a
        # terminal status has already been able to read every event.
        await emit("trip", phase, final + detail)
        await trips.finish_trip(self._db, trip_id, status, result, error, datetime.now(UTC))
        logger.info(
            "trip %s finished status=%s calls=%d tokens=%d cost_usd=%s",
            trip_id,
            status,
            summary.calls,
            tokens,
            summary.cost_usd,
        )
