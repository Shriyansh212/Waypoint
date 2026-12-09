from pymongo import AsyncMongoClient

from app.config import Settings


def create_client(settings: Settings) -> AsyncMongoClient:
    # Short selection timeout so /health fails fast when Mongo is down (Atlas needs a few seconds
    # to resolve its SRV record on a cold start, so not shorter than this).
    # tz_aware: datetimes read back are UTC-aware, matching what we write.
    return AsyncMongoClient(settings.mongo_url, serverSelectionTimeoutMS=5000, tz_aware=True)
