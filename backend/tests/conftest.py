import asyncio
import json
from pathlib import Path

import httpx
import pytest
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
