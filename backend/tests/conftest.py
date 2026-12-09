import asyncio

import pytest
from pytest_socket import disable_socket, enable_socket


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
