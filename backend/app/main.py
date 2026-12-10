import asyncio
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pymongo.errors import PyMongoError

from app.api import auth, chat, groups, health, places, shared, trips
from app.api.csrf import RequireCustomHeader
from app.chat.services import default_services
from app.config import get_settings
from app.services.accounts import Accounts, google_verifier
from app.services.groups import GroupService
from app.services.pdf import PdfService, http_fetcher
from app.services.ratelimit import GenerationLimiter
from app.services.trip_editor import default_editor
from app.services.trip_runner import TripRunner
from app.services.weather import build_watcher
from app.store import trips as trip_store
from app.store.mongo import create_client

logger = logging.getLogger("waypoint")
# Show our own INFO logs (trip progress, per-call token usage) without touching the root
# logger: httpx logs request URLs at INFO, and Geoapify puts its API key in the URL.
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    app.state.mongo = create_client(settings)
    app.state.db = app.state.mongo[settings.mongo_db]
    app.state.settings = settings
    app.state.tasks = set()  # running trip tasks, kept so they are not garbage collected
    app.state.trip_runner = TripRunner(app.state.db, settings)
    app.state.trip_editor = default_editor(app.state.db, settings)
    app.state.accounts = Accounts(
        app.state.db,
        google_verifier(settings.google_client_id) if settings.google_client_id else None,
        settings.session_days,
    )
    app.state.limiter = GenerationLimiter(
        app.state.db,
        settings.generations_per_day,
        settings.anon_generations_per_day,
        settings.ip_limit_per_day,
    )
    secret = settings.group_secret.get_secret_value()
    if not secret:
        logger.warning("GROUP_SECRET is not set: group links will stop working at every restart")
        secret = secrets.token_hex(32)
    app.state.groups = GroupService(
        app.state.db,
        secret,
        app.state.trip_runner,
        app.state.trip_editor,
        app.state.tasks,
        invite_days=settings.group_invite_days,
    )
    app.state.chat = default_services(settings, app.state.db)
    app.state.pdf = PdfService(app.state.db, http_fetcher(settings.http_user_agent))
    if settings.forecast_fixture:
        logging.getLogger("waypoint").warning(
            "FORECAST_FIXTURE=%s: weather is canned, not real. Staging only.",
            settings.forecast_fixture,
        )
    app.state.weather = build_watcher(app.state.db, settings, app.state.trip_editor, app.state.chat)
    if (
        settings.weather_job_interval_hours > 0
    ):  # see README: free hosts sleep, so also see the script
        app.state.tasks.add(
            asyncio.create_task(
                app.state.weather.run_forever(settings.weather_job_interval_hours),
                name="weather-job",
            )
        )
    try:
        await trip_store.ensure_indexes(app.state.db)
        await app.state.accounts.ensure_indexes()
        await app.state.limiter.ensure_indexes()
        failed = await trip_store.mark_interrupted(app.state.db, datetime.now(UTC))
        if failed:
            logger.warning("marked %d interrupted trip(s) as failed", failed)
    except PyMongoError:
        logger.warning("could not check for interrupted trips (Mongo unavailable)")
    try:
        yield
    finally:
        for task in list(app.state.tasks):
            task.cancel()
        await app.state.mongo.close()


app = FastAPI(title="Waypoint", lifespan=lifespan)


def install_cors(application: FastAPI, origins: list[str], origin_regex: str = "") -> None:
    """Allow exactly the listed origins (plus any matching the optional regex); nothing else
    gets CORS."""
    if "*" in origins:
        raise ValueError("CORS_ORIGINS must list exact origins, not '*'")
    if origin_regex in (".*", ".+"):
        raise ValueError("CORS_ORIGIN_REGEX must be specific, not match-everything")
    if origins or origin_regex:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_origin_regex=origin_regex or None,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "Last-Event-ID", "X-Waypoint"],
            allow_credentials=True,  # the session cookie; origins are exact, never "*"
            max_age=600,
        )


# added first, so it sits inside the CORS layer and its refusals still carry CORS headers
app.add_middleware(RequireCustomHeader)
install_cors(app, get_settings().cors_origin_list, get_settings().cors_origin_regex)
app.include_router(health.router)
app.include_router(places.router)
app.include_router(auth.router)
app.include_router(groups.router)
app.include_router(shared.router)
app.include_router(trips.router)
app.include_router(chat.router)
