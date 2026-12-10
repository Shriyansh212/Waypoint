import httpx
import pytest
from pydantic import BaseModel

from app.planner.llm import LLMTransientError, OpenAICompatClient


class Answer(BaseModel):
    x: int


def make(statuses, seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["authorization"])
        status = statuses[len(seen) - 1]
        if status != 200:
            return httpx.Response(status, text="no")
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"x": 1}'}}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatClient("groq", "k1, k2,k3", http=http)


def test_rate_limited_key_falls_over_to_next(run_async):
    seen: list[str] = []
    client = make([429, 401, 200], seen)
    assert (run_async(client.generate_structured("p", Answer))).x == 1
    assert seen == ["Bearer k1", "Bearer k2", "Bearer k3"]


def test_calls_rotate_keys(run_async):
    seen: list[str] = []
    client = make([200, 200], seen)
    run_async(client.generate_structured("p", Answer))
    run_async(client.generate_structured("p", Answer))
    assert seen == ["Bearer k1", "Bearer k2"]


def test_all_keys_rate_limited_is_transient(run_async):
    client = make([429, 429, 429], [])
    with pytest.raises(LLMTransientError):
        run_async(client.generate_structured("p", Answer))


def test_the_quick_tier_asks_groq_for_low_reasoning_effort(run_async):
    import json

    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"x": 1}'}}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = OpenAICompatClient("groq", "k1", http=http)
    run_async(client.generate_structured("p", Answer))
    run_async(client.generate_structured("p", Answer, model="claude-haiku-5-5"))

    assert "reasoning_effort" not in bodies[0]  # planning keeps the model's default effort
    assert bodies[1]["reasoning_effort"] == "low"  # chat does not need a long think
