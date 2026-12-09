from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health
from app.config import get_settings
from app.store.mongo import create_client


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    app.state.mongo = create_client(settings)
    app.state.db = app.state.mongo[settings.mongo_db]
    try:
        yield
    finally:
        await app.state.mongo.close()


app = FastAPI(title="Waypoint", lifespan=lifespan)
app.include_router(health.router)
