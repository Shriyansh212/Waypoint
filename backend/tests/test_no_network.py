import asyncio
import socket

import pytest
from pytest_socket import SocketBlockedError

# SocketBlockedError also emits a UserWarning when raised; expected in these tests.
pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


def test_network_access_is_blocked():
    with pytest.raises(SocketBlockedError):
        socket.create_connection(("example.com", 80), timeout=1)


def test_network_stays_blocked_inside_run_async(run_async):
    async def try_connect():
        await asyncio.open_connection("127.0.0.1", 27017)

    with pytest.raises(SocketBlockedError):
        run_async(try_connect())
