import asyncio
import json
from types import SimpleNamespace

from pymongo.errors import ServerSelectionTimeoutError

from app.api.health import health


class FakeAdmin:
    def __init__(self, error: Exception | None):
        self._error = error

    async def command(self, name: str):
        if self._error:
            raise self._error
        return {"ok": 1}


def make_request(error: Exception | None = None):
    mongo = SimpleNamespace(admin=FakeAdmin(error))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(mongo=mongo)))


def test_health_ok_when_mongo_pings():
    response = asyncio.run(health(make_request()))
    assert response.status_code == 200
    assert json.loads(response.body) == {"status": "ok", "db": "connected"}


def test_health_503_when_mongo_down():
    response = asyncio.run(health(make_request(ServerSelectionTimeoutError("down"))))
    assert response.status_code == 503
    assert json.loads(response.body) == {"status": "ok", "db": "unavailable"}
