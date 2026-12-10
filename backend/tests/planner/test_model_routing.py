"""Claude model names never reach Groq or Gemini: they run the one model configured for them."""

import json

import httpx
import pytest
from pydantic import BaseModel

from app.chat.agent import CHAT_MODEL
from app.config import Settings
from app.graph.nodes import HAIKU, SONNET
from app.planner.llm import OpenAICompatClient, RetryingLLMClient, create_llm_client
from app.services.weather import TAG_MODEL


class Answer(BaseModel):
    x: int


def client_for(provider: str, bodies: list[dict], model: str | None = None) -> OpenAICompatClient:
    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"x": 1}'}}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatClient(provider, "k", model, http=http)


# chat answers, venue tagging, and the planner's quick and strong steps
CLAUDE_NAMES = {
    "chat": CHAT_MODEL,
    "venue tags": TAG_MODEL,
    "parse/research": HAIKU,
    "pick": SONNET,
}


@pytest.mark.parametrize("name", CLAUDE_NAMES.values(), ids=CLAUDE_NAMES.keys())
@pytest.mark.parametrize(
    ("provider", "expected"),
    [("groq", "openai/gpt-oss-120b"), ("gemini", "gemini-2.5-flash")],
)
def test_a_claude_model_name_is_replaced_by_the_providers_own_model(
    run_async, provider, expected, name
):
    bodies: list[dict] = []
    run_async(client_for(provider, bodies).generate_structured("p", Answer, model=name))
    assert bodies[0]["model"] == expected
    assert "claude" not in json.dumps(bodies[0]["model"]).lower()


def test_llm_model_overrides_the_default_for_every_tier(run_async):
    bodies: list[dict] = []
    client = client_for("groq", bodies, "qwen/qwen3.8-27b")
    run_async(client.generate_structured("p", Answer, model=CHAT_MODEL))
    run_async(client.generate_structured("p", Answer, model=SONNET))
    assert [b["model"] for b in bodies] == ["qwen/qwen3.8-27b"] * 2
    assert all("reasoning_effort" not in b for b in bodies)  # only gpt-oss models accept it


def test_a_claude_model_in_llm_model_is_ignored_with_the_default_used(run_async):
    bodies: list[dict] = []
    run_async(client_for("groq", bodies, "claude-sonnet-5-5").generate_structured("p", Answer))
    assert bodies[0]["model"] == "openai/gpt-oss-120b"


def test_chat_and_venue_tagging_ask_groq_for_low_effort_and_planning_does_not(run_async):
    bodies: list[dict] = []
    client = client_for("groq", bodies)
    for model in (CHAT_MODEL, TAG_MODEL, SONNET):
        run_async(client.generate_structured("p", Answer, model=model))
    assert [b.get("reasoning_effort") for b in bodies] == ["low", "low", None]


def test_gemini_never_gets_a_reasoning_effort_field(run_async):
    bodies: list[dict] = []
    run_async(client_for("gemini", bodies).generate_structured("p", Answer, model=CHAT_MODEL))
    assert "reasoning_effort" not in bodies[0]


def test_the_factory_builds_a_groq_client_with_llm_model_from_settings():
    settings = Settings(
        _env_file=None, llm_provider="groq", groq_api_key="k1,k2", llm_model="openai/gpt-oss-20b"
    )
    client = create_llm_client(settings)
    assert isinstance(client, RetryingLLMClient)
    assert client.inner.resolve_model(CHAT_MODEL) == "openai/gpt-oss-20b"
