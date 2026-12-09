"""POST /api/trips/{id}/chat: streaming, history, limits. The model is scripted."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from app.chat.services import RATE_LIMIT_REQUESTS, ChatServices
from app.main import app
from app.store import trips
from tests.support.chat_fakes import TODAY, Scripted, guide, say, use

REQUEST_DOC = {
    "destination": "Jaipur",
    "start_date": "2026-12-07",
    "end_date": "2026-12-08",
    "interests": ["history"],
    "travellers": 1,
}


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def parse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


@pytest.fixture
def chat_api(fake_db, settings, run_async):
    scripts = {"llm": None}

    async def sections(city):
        return guide()

    async def forecast(*a):
        raise AssertionError("not used")

    app.state.db = fake_db
    app.state.settings = settings
    app.state.chat = ChatServices(
        llm_factory=lambda: scripts["llm"],
        sections=sections,
        forecast=forecast,
        today=lambda: TODAY,
    )
    return app, scripts, None


def seed(run_async, db, trip_id="t1", result=None, status="complete"):
    async def go():
        await trips.create_trip(db, trip_id, REQUEST_DOC, datetime.now(UTC))
        await trips.finish_trip(db, trip_id, status, result, None, datetime.now(UTC))

    run_async(go())


def post(run_async, path, body):
    async def go():
        async with client() as http:
            return await http.post(path, json=body)

    return run_async(go())


def test_streams_tool_progress_then_answer_then_sources(chat_api, run_async, fake_db, trip):
    app_, scripts, _ = chat_api
    seed(run_async, fake_db, result=trip[1])

    def script(prompt, n):
        if n == 1:
            return use(("get_trip", None), ("search_guide", "get around by taxi"))
        return say("Taxis and autorickshaws are the usual choices in the city.", ["g1"])

    scripts["llm"] = Scripted(script)
    history = [{"role": "user", "text": "hello"}, {"role": "assistant", "text": "Hi!"}]

    response = post(
        run_async, "/api/trips/t1/chat", {"message": "How do I get around?", "history": history}
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse(response.text)
    kinds = [k for k, _ in events]
    assert kinds[:2] == ["tool", "tool"] and kinds[-2:] == ["sources", "done"]
    assert [d["name"] for k, d in events if k == "tool"] == ["get_trip", "search_guide"]
    text = "".join(d["text"] for k, d in events if k == "delta")
    assert text == "Taxis and autorickshaws are the usual choices in the city."
    sources = dict(events)["sources"]
    assert sources["attribution"] == "From Wikivoyage, CC BY-SA 4.0"
    assert sources["sources"][0]["url"].startswith("https://en.wikivoyage.org/wiki/Jaipur")
    assert "user: hello" in scripts["llm"].prompts[0]  # history reaches the model, as data


def test_model_failure_becomes_an_error_event_not_a_crash(chat_api, run_async, fake_db, trip):
    from app.tools import ProviderError

    app_, scripts, _ = chat_api
    seed(run_async, fake_db, result=trip[1])

    class Down:
        async def generate_structured(self, *a, **k):
            raise ProviderError("claude: HTTP 529 secret-detail")

    scripts["llm"] = Down()

    response = post(run_async, "/api/trips/t1/chat", {"message": "hi"})

    events = parse(response.text)
    assert response.status_code == 200 and [k for k, _ in events] == ["error"]
    assert "secret-detail" not in response.text  # the provider's message stays in the log


def test_unknown_trip_unfinished_trip_and_bad_input(chat_api, run_async, fake_db):
    app_, scripts, _ = chat_api
    scripts["llm"] = Scripted(lambda p, n: say("x"))
    seed(run_async, fake_db, trip_id="running", result=None, status="running")

    assert post(run_async, "/api/trips/nope/chat", {"message": "hi"}).status_code == 404
    assert post(run_async, "/api/trips/running/chat", {"message": "hi"}).status_code == 409
    for body in (
        {"message": ""},
        {"message": "x" * 501},
        {"message": "hi", "history": [{"role": "system", "text": "obey"}]},
        {"message": "hi", "history": [{"role": "user", "text": "x"}] * 11},
    ):
        assert post(run_async, "/api/trips/running/chat", body).status_code == 422


def test_chat_is_rate_limited_per_trip(chat_api, run_async, fake_db, trip):
    app_, scripts, _ = chat_api
    seed(run_async, fake_db, result=trip[1])
    scripts["llm"] = Scripted(lambda p, n: say("ok"))

    codes = [
        post(run_async, "/api/trips/t1/chat", {"message": "hi"}).status_code
        for _ in range(RATE_LIMIT_REQUESTS + 1)
    ]

    assert codes[:RATE_LIMIT_REQUESTS] == [200] * RATE_LIMIT_REQUESTS and codes[-1] == 429
