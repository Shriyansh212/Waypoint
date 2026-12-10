import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import bson
import httpx
import pytest
from bson.codec_options import CodecOptions
from pymongo.errors import DuplicateKeyError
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


def _op_holds(op, present, have, arg):
    if op == "$exists":
        return present == arg
    if not present:
        return False
    if op == "$in":
        return have in arg
    if op == "$lt":
        return have < arg
    if op == "$gt":
        return have > arg
    return have <= arg if op == "$lte" else have >= arg


class FakeCollection:
    """The slice of the async pymongo collection API that app.store.cache uses."""

    def __init__(self):
        self.docs: dict = {}
        self._auto = 0

    @staticmethod
    def _matches(doc, flt):
        """Equality, $exists, $in, $lte and $gte, on plain or dotted keys."""

        def lookup(key):
            value = doc
            for part in key.split("."):
                if not isinstance(value, dict) or part not in value:
                    return False, None
                value = value[part]
            return True, value

        for key, want in flt.items():
            present, have = lookup(key)
            if isinstance(want, dict) and want and all(k.startswith("$") for k in want):
                if not all(_op_holds(op, present, have, arg) for op, arg in want.items()):
                    return False
            elif have != want:
                return False
        return True

    async def find_one(self, flt, projection=None):
        doc = next((d for d in self.docs.values() if self._matches(d, flt)), None)
        if doc is None:
            return None
        doc = _bson_roundtrip(doc)
        for key, keep in (projection or {}).items():
            assert keep == 0, "fake only supports exclusion projections"
            doc.pop(key, None)
        return doc

    async def replace_one(self, flt, doc, upsert=False):
        assert set(flt) == {"_id"}, "fake only supports _id filters"
        self.docs[flt["_id"]] = _bson_roundtrip(doc)

    def find(self, flt, projection=None):
        return FakeCursor([_bson_roundtrip(d) for d in self.docs.values() if self._matches(d, flt)])

    @staticmethod
    def _apply(doc, update):
        for key, value in update.get("$set", {}).items():
            # Dotted paths, with digits indexing lists, like the real driver.
            *parents, last = key.split(".")
            target = doc
            for part in parents:
                if isinstance(target, list):
                    target = target[int(part)]
                else:
                    target = target.setdefault(part, {})
            if isinstance(target, list):
                target[int(last)] = value
            else:
                target[last] = value
        for key, value in update.get("$inc", {}).items():
            doc[key] = doc.get(key, 0) + value
        for key in update.get("$unset", {}):
            doc.pop(key, None)
        for key, value in update.get("$push", {}).items():
            items = doc.setdefault(key, [])
            if isinstance(value, dict) and "$each" in value:
                items.extend(value["$each"])
                if "$slice" in value:
                    items[:] = items[value["$slice"] :]  # negative: keep the newest
            else:
                items.append(value)
        for key in update.get("$pop", {}):
            doc[key].pop()

    async def update_one(self, flt, update, upsert=False):
        assert "_id" in flt, "fake needs an _id in the filter"
        doc = self.docs.get(flt["_id"])
        if doc is None or not self._matches(doc, flt):
            return SimpleNamespace(matched_count=0)  # the real driver no-ops when nothing matches
        self._apply(doc, update)
        self.docs[flt["_id"]] = _bson_roundtrip(doc)  # reject non-BSON values, like the driver
        return SimpleNamespace(matched_count=1)

    async def update_many(self, flt, update):
        hits = [d for d in self.docs.values() if self._matches(d, flt)]
        for doc in hits:
            self._apply(doc, update)
        return SimpleNamespace(modified_count=len(hits))

    async def insert_one(self, doc):
        if doc["_id"] in self.docs:
            raise DuplicateKeyError("duplicate _id")
        self.docs[doc["_id"]] = _bson_roundtrip(dict(doc))

    async def delete_one(self, flt):
        doc = next((d for d in self.docs.values() if self._matches(d, flt)), None)
        if doc is not None:
            del self.docs[doc["_id"]]
        return SimpleNamespace(deleted_count=int(doc is not None))

    async def create_index(self, *args, **kwargs):
        return None

    async def insert_many(self, docs):
        for doc in docs:
            self._auto += 1
            self.docs[f"auto-{self._auto}"] = _bson_roundtrip(dict(doc))


class FakeDb:
    def __init__(self):
        self._collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self._collections.setdefault(name, FakeCollection())


@pytest.fixture(autouse=True)
def fresh_cookies():
    """Every test starts as a new browser: no cookies from the previous one, and none of the
    account machinery (sign-in, daily allowance) left on the app by a test that wired it."""
    from app.main import app
    from tests.support import http

    http.JAR.clear()
    yield
    for name in ("accounts", "limiter"):
        if hasattr(app.state, name):
            delattr(app.state, name)


@pytest.fixture
def fake_db():
    return FakeDb()


@pytest.fixture(autouse=True)
def no_retry_backoff(monkeypatch):
    monkeypatch.setattr(_http, "BACKOFF_SECONDS", 0)


@pytest.fixture
def settings():
    return Settings(
        _env_file=None, geoapify_key="test-key", ors_key="test-key", session_cookie_secure=False
    )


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


_TRIP: dict = {}


@pytest.fixture
def trip(run_async):
    """(request, result) documents of a real planned trip, as stored: built once by the real
    graph with fake tools, then reused by the chat tests."""
    if not _TRIP:
        from app.services.trip_result import build_result  # noqa: PLC0415
        from tests.support.graph_fakes import (  # noqa: PLC0415
            EIGHT,
            FakeLLM,
            brief,
            pick,
            request,
            run,
            writer,
        )

        llm = FakeLLM(BriefDraft=brief, PickDraft=pick(*EIGHT), WriterDraft=writer)
        req = request()
        state = run(run_async, llm, req)
        _TRIP["doc"] = (req.model_dump(mode="json"), build_result(state).model_dump(mode="json"))
    return _TRIP["doc"]


@pytest.fixture(autouse=True)
def no_nearby_photo_lookups(request, monkeypatch):
    """Trips planned in tests have named places but no Wikimedia stubs: without this the
    name-and-position photo lookup would try the real network (blocked, and swallowed as "no
    photo"). The photo tests exercise it themselves."""
    if request.module.__name__.endswith("test_photos"):
        return
    from app.services import photos

    async def none(*args, **kwargs):
        return None

    monkeypatch.setattr(photos, "photo_for_name_near", none)


@pytest.fixture(autouse=True)
def no_background_photo_retries(monkeypatch):
    """Opening a trip starts a background photo retry. API tests do not want a task outliving
    the request (it would run on a loop the next test has closed); the retry has its own tests."""
    from app.api import trips

    async def nothing(*args, **kwargs):
        return False

    monkeypatch.setattr(trips, "maybe_backfill", nothing)
