import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import bson
import httpx
import pytest
from bson.codec_options import CodecOptions
from pytest_socket import disable_socket, enable_socket

from app.config import Settings
from app.tools import _http

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def run_async():
    """Run a coroutine to completion while network access stays blocked.

    On Windows, asyncio's event loop opens an internal loopback socketpair when it is
    created. Sockets are enabled only for that one call, then blocked again, so anything
    the coroutine itself tries to open (live API, Mongo, DNS) still fails loudly.
    """

    def _run(coro):
        enable_socket()
        try:
            loop = asyncio.new_event_loop()
        finally:
            disable_socket(allow_unix_socket=True)
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    return _run


_BSON = CodecOptions(tz_aware=True)


def _bson_roundtrip(doc: dict) -> dict:
    """Encode and decode like the real driver, so non-BSON values (e.g. datetime.time) fail."""
    return bson.decode(bson.encode(doc), codec_options=_BSON)


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    async def to_list(self, length=None):
        return self._docs


class FakeCollection:
    """The slice of the async pymongo collection API that app.store.cache uses."""

    def __init__(self):
        self.docs: dict = {}
        self._auto = 0

    async def find_one(self, flt):
        doc = self.docs.get(flt["_id"])
        return _bson_roundtrip(doc) if doc is not None else None

    async def replace_one(self, flt, doc, upsert=False):
        assert set(flt) == {"_id"}, "fake only supports _id filters"
        self.docs[flt["_id"]] = _bson_roundtrip(doc)

    def find(self, flt):
        ids = flt["_id"]["$in"]
        return FakeCursor([_bson_roundtrip(d) for key, d in self.docs.items() if key in ids])

    @staticmethod
    def _apply(doc, update):
        for key, value in update.get("$set", {}).items():
            doc[key] = value
        for key, value in update.get("$push", {}).items():
            doc.setdefault(key, []).append(value)

    async def update_one(self, flt, update, upsert=False):
        assert set(flt) == {"_id"}, "fake only supports _id filters"
        doc = self.docs[flt["_id"]]  # the real driver would no-op on a missing doc
        self._apply(doc, update)
        self.docs[flt["_id"]] = _bson_roundtrip(doc)  # reject non-BSON values, like the driver

    async def update_many(self, flt, update):
        hits = [d for d in self.docs.values() if all(d.get(k) == v for k, v in flt.items())]
        for doc in hits:
            self._apply(doc, update)
        return SimpleNamespace(modified_count=len(hits))

    async def insert_many(self, docs):
        for doc in docs:
            self._auto += 1
            self.docs[f"auto-{self._auto}"] = _bson_roundtrip(dict(doc))


class FakeDb:
    def __init__(self):
        self._collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self._collections.setdefault(name, FakeCollection())


@pytest.fixture
def fake_db():
    return FakeDb()


@pytest.fixture(autouse=True)
def no_retry_backoff(monkeypatch):
    monkeypatch.setattr(_http, "BACKOFF_SECONDS", 0)


@pytest.fixture
def settings():
    return Settings(_env_file=None, geoapify_key="test-key", ors_key="test-key")


@pytest.fixture
def load_fixture():
    def _load(name: str):
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    return _load


@pytest.fixture
def make_client():
    """An httpx client whose transport is `handler(request) -> Response`; no sockets."""

    def _make(handler) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    return _make
