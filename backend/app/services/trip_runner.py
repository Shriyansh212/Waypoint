"""Runs one trip in the background: graph -> stored events, usage and result."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings
from app.graph import GraphDeps, UserRequest, build_graph, default_tools, run_trip
from app.graph.deps import Emit
from app.graph.multicity import plan_multi_city
from app.models.geo import Photo
from app.models.group import Ballot
from app.models.trip import TripEvent
from app.planner.llm import LLMUsage, UsageSink, create_llm_client
from app.services.group_filter import filter_candidates
from app.services.group_merge import build_ballots
from app.services.photos import photos_for_places
from app.services.trip_result import build_result, build_snapshot, merge_legs
from app.services.usage import summarize_usage
from app.store import trips

logger = logging.getLogger("waypoint.trips")

DepsFactory = Callable[[str, Emit, UsageSink], GraphDeps]
PhotoFetcher = Callable[..., Awaitable[dict[str, Photo]]]
GroupDone = Callable[[str, str, str, list[Ballot]], Awaitable[None]]


def default_deps_factory(db: AsyncDatabase, settings: Settings) -> DepsFactory:
    def make(trip_id: str, emit: Emit, on_usage: UsageSink) -> GraphDeps:
        return GraphDeps(
            llm=create_llm_client(settings, on_usage=on_usage),
            tools=default_tools(db, settings=settings, trip_id=trip_id),
            emit=emit,
        )

    return make


def _plan_data(states, transfer_violations=(), transfer_checks: int = 0) -> dict | None:
    """The per-city snapshots, in leg order, or None if any city has none (then the trip
    cannot be edited, and the API says so)."""
    snapshots = [build_snapshot(s) for s in states]
    if not snapshots or any(sn is None for sn in snapshots):
        return None
    return {
        "legs": [sn.model_dump(mode="json") for sn in snapshots if sn is not None],
        "transfer_violations": [v.model_dump(mode="json") for v in transfer_violations],
        "transfer_checks": transfer_checks,
    }


def _failure_reason(state) -> str | None:
    """Why a run failed, in the words the failing step gave the traveller: the last error
    event. Without it the page could only say that planning stopped."""
    if state.status != "failed":
        return None
    for event in reversed(state.progress):
        if event.status == "error":
            return event.message
    return None


class TripRunner:
    def __init__(
        self,
        db: AsyncDatabase,
        settings: Settings,
        deps_factory: DepsFactory | None = None,
        photo_fetcher: PhotoFetcher = photos_for_places,
    ) -> None:
        # Group trips: called with (group_id, trip_id, status, ballots) once the trip is stored.
        self.on_group_done: GroupDone | None = None
        self._db = db
        self._settings = settings
        self._photo_fetcher = photo_fetcher
        self._make_deps = deps_factory or default_deps_factory(db, settings)

    async def run(self, trip_id: str, request: UserRequest, group_id: str | None = None) -> None:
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

        status, result, error, plan_data, ballots = "failed", None, None, None, []
        try:
            deps = self._make_deps(trip_id, emit, on_usage)
            status, result_model, error, plan_data, ballots = await self._plan(deps, request, emit)
            result = result_model.model_dump(mode="json") if result_model else None
            final = {
                "complete": "Your trip is ready",
                "needs_user_input": "The plan needs your attention",
                "failed": "Planning failed",
            }[status]
        except asyncio.CancelledError:
            error, final = "Planning was cancelled.", "Planning was cancelled"
            await self._finish(
                trip_id, emit, usage_calls, status, result, error, final, "error", plan_data
            )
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
            plan_data,
        )
        if group_id and self.on_group_done:
            try:
                await self.on_group_done(group_id, trip_id, status, ballots)
            except Exception:
                logger.exception("could not tell group %s that trip %s finished", group_id, trip_id)

    async def _plan(self, deps, request: UserRequest, emit):
        """(status, TripResult | None, error, plan_data, ballots) for a single-city or multi-city
        request. `ballots` is only filled for a group trip (single city).

        `plan_data` is what the editor needs later (see services/trip_editor.py)."""
        if not request.legs:
            state = await run_trip(build_graph(deps), request)
            photos = await self._photos(state, emit)
            return (
                state.status,
                build_result(state, photos),
                _failure_reason(state),
                _plan_data([state]),
                self._ballots(state, request),
            )

        outcome = await plan_multi_city(deps, request)
        if not outcome.legs:
            return outcome.status, None, outcome.error, None, []
        results = [build_result(s, await self._photos(s, emit)) for s in outcome.legs]
        merged = merge_legs(results, outcome.transfers, outcome.violations, outcome.transfer_checks)
        data = _plan_data(outcome.legs, outcome.violations, outcome.transfer_checks)
        return outcome.status, merged, None, data, []

    @staticmethod
    def _ballots(state, request: UserRequest) -> list[Ballot]:
        """The contested slots of a group plan, from the candidates the picker had."""
        group = request.group
        if not (group and state.candidates and state.plan):
            return []
        pool, _, _ = filter_candidates(
            state.candidates.places, state.candidates.by_interest, group.dealbreakers
        )
        return build_ballots(state.plan, state.shortlist, pool, group)

    async def _photos(self, state, emit) -> dict[str, Photo]:
        """Pictures for the scheduled places, after the plan is done. Never fails the trip."""
        if not (state.candidates and state.plan):
            return {}
        scheduled = {s.place_id for d in state.plan for s in d.stops}
        places = [p for p in state.candidates.places if p.id in scheduled]
        try:
            await emit("photos", "start", "Finding photos")
            photos = await self._photo_fetcher(places, db=self._db, settings=self._settings)
        except Exception:
            logger.exception("photo step failed")
            await emit("photos", "warning", "Photos are unavailable")
            return {}
        await emit("photos", "done", f"Found photos for {len(photos)} of {len(places)} places")
        return photos

    async def _finish(
        self, trip_id, emit, usage_calls, status, result, error, final, phase, plan_data=None
    ):
        summary = summarize_usage(usage_calls)
        cost = f", about ${summary.cost_usd:.2f}" if summary.cost_usd is not None else ""
        tokens = summary.input_tokens + summary.output_tokens
        detail = (
            f" ({summary.calls} Claude calls, {tokens:,} tokens{cost})" if summary.calls else ""
        )
        # The last event is written before the status flips, so a client that sees a
        # terminal status has already been able to read every event.
        await emit("trip", phase, final + detail)
        await trips.finish_trip(
            self._db, trip_id, status, result, error, datetime.now(UTC), plan_data
        )
        logger.info(
            "trip %s finished status=%s calls=%d tokens=%d cost_usd=%s",
            trip_id,
            status,
            summary.calls,
            tokens,
            summary.cost_usd,
        )
