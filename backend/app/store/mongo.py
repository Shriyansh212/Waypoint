from pymongo import AsyncMongoClient

from app.config import Settings


def create_client(settings: Settings) -> AsyncMongoClient:
    # Short selection timeout so /health fails fast when Mongo is down.
    # tz_aware: datetimes read back are UTC-aware, matching what we write.
    return AsyncMongoClient(settings.mongo_url, serverSelectionTimeoutMS=2000, tz_aware=True)
