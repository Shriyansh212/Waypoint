import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from app.config import Settings
from app.planner import llm
from app.planner.llm import (
    AnthropicApiClient,
    ClaudeCliClient,
    LLMTransientError,
    LLMUsage,
    RetryingLLMClient,
    create_llm_client,
    current_node,
)
from app.tools import MissingApiKeyError, ToolError


class Answer(BaseModel):
    city: str
    days: int


GOOD = {"city": "Jaipur", "days": 3}


def envelope(**fields) -> bytes:
    return json.dumps({"type": "result", "is_error": False, **fields}).encode()


class FakeProc:
    def __init__(self, stdout=b"", stderr=b"", returncode=0, hang=False):
        self.returncode = returncode
        self.kill = MagicMock()
        self.wait = AsyncMock()
        self.sent_input = None
        self._stdout, self._stderr, self._hang = stdout, stderr, hang

    async def communicate(self, input=None):
        self.sent_input = input
        if self._hang:
            await asyncio.sleep(3600)
        return self._stdout, self._stderr


@pytest.fixture
def cli(monkeypatch):
    """Patch which() and create_subprocess_exec; the real binary is never spawned."""
    state = SimpleNamespace(proc=FakeProc(), calls=[])
    monkeypatch.setattr(llm.shutil, "which", lambda name: rf"C:\bin\{name}.cmd")

    async def fake_exec(*args, **kwargs):
        state.calls.append((args, kwargs))
        return state.proc

    monkeypatch.setattr(llm.asyncio, "create_subprocess_exec", fake_exec)
    return state


# ---- ClaudeCliClient -------------------------------------------------------------


def test_cli_uses_structured_output(cli, run_async):
    cli.proc = FakeProc(stdout=envelope(structured_output=GOOD, result=""))
    prompt = "x" * 20_000  # longer than Windows' 8,191-char command line limit

    result = run_async(ClaudeCliClient().generate_structured(prompt, Answer))

    assert result == Answer(city="Jaipur", days=3)
    args, kwargs = cli.calls[0]
    assert args[0] == r"C:\bin\claude.cmd"
    assert list(args[1:6]) == [
        "-p",
        "--no-session-persistence",
        "--output-format",
        "json",
        "--json-schema",
    ]
    assert json.loads(args[6]) == Answer.model_json_schema()
    assert prompt not in args  # prompt travels on stdin, never argv
    assert cli.proc.sent_input == prompt.encode("utf-8")
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == asyncio.subprocess.PIPE


def test_cli_falls_back_to_result_json(cli, run_async):
    cli.proc = FakeProc(stdout=envelope(result=json.dumps(GOOD)))
    assert run_async(ClaudeCliClient().generate_structured("p", Answer)).city == "Jaipur"


def test_cli_fallback_tolerates_code_fences(cli, run_async):
    fenced = "```json\n" + json.dumps(GOOD) + "\n```"
    cli.proc = FakeProc(stdout=envelope(result=fenced))
    assert run_async(ClaudeCliClient().generate_structured("p", Answer)).days == 3


def test_cli_missing_binary(monkeypatch, run_async):
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    spawn = AsyncMock()
    monkeypatch.setattr(llm.asyncio, "create_subprocess_exec", spawn)

    with pytest.raises(ToolError, match="not found"):
        run_async(ClaudeCliClient("nope").generate_structured("p", Answer))
    spawn.assert_not_called()


def test_cli_non_zero_exit_includes_stderr(cli, run_async):
    cli.proc = FakeProc(stderr=b"Not logged in", returncode=1)
    with pytest.raises(ToolError, match=r"code 1.*Not logged in"):
        run_async(ClaudeCliClient().generate_structured("p", Answer))


@pytest.mark.parametrize(
    "stdout",
    [
        b"not json at all",
        envelope(result="plain prose, not json"),
        envelope(structured_output={"city": "Jaipur"}),  # missing field
        envelope(structured_output={"city": "Jaipur", "days": "many"}),  # wrong type
        envelope(),  # neither field present
        envelope(is_error=True, result="boom").replace(b'"is_error": false', b'"is_error": true'),
    ],
)
def test_cli_bad_output_raises_tool_error(cli, run_async, stdout):
    cli.proc = FakeProc(stdout=stdout)
    with pytest.raises(ToolError):
        run_async(ClaudeCliClient().generate_structured("p", Answer))


def test_cli_timeout_kills_process(cli, run_async):
    cli.proc = FakeProc(hang=True)
    with pytest.raises(ToolError, match="timed out"):
        run_async(ClaudeCliClient(timeout=0.01).generate_structured("p", Answer))
    cli.proc.kill.assert_called_once()
    cli.proc.wait.assert_awaited_once()


# ---- AnthropicApiClient ----------------------------------------------------------


def fake_sdk(parsed=None, stop_reason="end_turn", error=None):
    sdk = MagicMock()
    sdk.messages.parse = AsyncMock(
        side_effect=error,
        return_value=SimpleNamespace(
            parsed_output=parsed,
            stop_reason=stop_reason,
            usage=SimpleNamespace(
                input_tokens=1000,
                output_tokens=200,
                cache_read_input_tokens=None,
                cache_creation_input_tokens=None,
            ),
        ),
    )
    return sdk


def test_api_client_returns_parsed_output(run_async):
    sdk = fake_sdk(parsed=Answer(**GOOD))
    client = AnthropicApiClient("k", client=sdk)

    assert run_async(client.generate_structured("plan a trip", Answer)) == Answer(**GOOD)
    kwargs = sdk.messages.parse.call_args.kwargs
    assert kwargs["output_format"] is Answer
    assert kwargs["messages"] == [{"role": "user", "content": "plan a trip"}]


def test_api_client_no_parsed_output(run_async):
    client = AnthropicApiClient("k", client=fake_sdk(parsed=None, stop_reason="refusal"))
    with pytest.raises(ToolError, match="refusal"):
        run_async(client.generate_structured("p", Answer))


def test_api_client_wraps_sdk_errors(run_async):
    err = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://example.test"))
    client = AnthropicApiClient("k", client=fake_sdk(error=err))
    with pytest.raises(LLMTransientError, match="connection failed"):  # worth retrying
        run_async(client.generate_structured("p", Answer))


# ---- factory ---------------------------------------------------------------------


def test_factory_defaults_to_cli():
    client = create_llm_client(Settings(_env_file=None))
    assert isinstance(client, RetryingLLMClient)
    assert isinstance(client.inner, ClaudeCliClient)


def test_factory_passes_cli_path():
    client = create_llm_client(Settings(_env_file=None, claude_cli_path="C:/x/claude.cmd"))
    assert client.inner._cli_path == "C:/x/claude.cmd"


def test_factory_anthropic_requires_key():
    with pytest.raises(MissingApiKeyError, match="ANTHROPIC_API_KEY"):
        create_llm_client(Settings(_env_file=None, llm_provider="anthropic", anthropic_api_key=""))


def test_factory_anthropic_with_key():
    settings = Settings(_env_file=None, llm_provider="anthropic", anthropic_api_key="sk-test")
    assert isinstance(create_llm_client(settings).inner, AnthropicApiClient)


def test_cli_passes_the_model_flag_only_when_asked(cli, run_async):
    cli.proc = FakeProc(stdout=envelope(structured_output=GOOD))
    run_async(ClaudeCliClient().generate_structured("p", Answer, model="claude-haiku-5-5"))
    args = cli.calls[0][0]
    assert args[args.index("--model") + 1] == "claude-haiku-5-5"

    cli.calls.clear()
    cli.proc = FakeProc(stdout=envelope(structured_output=GOOD))
    run_async(ClaudeCliClient().generate_structured("p", Answer))
    assert "--model" not in cli.calls[0][0]


def test_api_client_uses_the_per_call_model(run_async):
    sdk = fake_sdk(parsed=Answer(**GOOD))
    client = AnthropicApiClient("k", model="default-model", client=sdk)

    run_async(client.generate_structured("p", Answer, model="claude-haiku-5-5"))
    run_async(client.generate_structured("p", Answer))

    models = [c.kwargs["model"] for c in sdk.messages.parse.call_args_list]
    assert models == ["claude-haiku-5-5", "default-model"]


# ---- usage reporting ---------------------------------------------------------------------

CLI_ENVELOPE = {
    "structured_output": GOOD,
    "total_cost_usd": 0.0084,
    "duration_ms": 1333,
    "usage": {"input_tokens": 2, "output_tokens": 111},
    "modelUsage": {
        "claude-haiku-5-5": {
            "inputTokens": 1180,
            "outputTokens": 130,
            "cacheReadInputTokens": 5,
            "cacheCreationInputTokens": 40851,
            "costUSD": 0.0084,
        }
    },
}


def test_cli_reports_usage_tagged_with_the_current_node(cli, run_async):
    cli.proc = FakeProc(stdout=envelope(**CLI_ENVELOPE))
    seen: list[LLMUsage] = []

    async def go():
        current_node.set("pick_places")
        return await ClaudeCliClient(on_usage=seen.append).generate_structured("p", Answer)

    run_async(go())

    [usage] = seen
    assert usage.node == "pick_places" and usage.model == "claude-haiku-5-5"
    assert (usage.input_tokens, usage.output_tokens) == (1180, 130)
    assert (usage.cache_read_tokens, usage.cache_creation_tokens) == (5, 40851)
    assert usage.cost_usd == 0.0084 and usage.cost_source == "reported"
    assert usage.duration_ms == 1333


def test_cli_usage_falls_back_to_the_usage_block(cli, run_async):
    data = {k: v for k, v in CLI_ENVELOPE.items() if k != "modelUsage"}
    cli.proc = FakeProc(stdout=envelope(**data))
    seen: list[LLMUsage] = []

    run_async(ClaudeCliClient(on_usage=seen.append).generate_structured("p", Answer, model="m"))

    assert seen[0].model == "m" and seen[0].input_tokens == 2 and seen[0].output_tokens == 111


def test_api_client_reports_usage_with_an_estimated_cost(run_async):
    seen: list[LLMUsage] = []
    client = AnthropicApiClient("k", client=fake_sdk(parsed=Answer(**GOOD)), on_usage=seen.append)

    run_async(client.generate_structured("p", Answer, model="claude-sonnet-5-5"))

    [usage] = seen
    assert (usage.input_tokens, usage.output_tokens) == (1000, 200)
    # 1000 * $2/M + 200 * $10/M = $0.004
    assert usage.cost_usd == pytest.approx(0.004) and usage.cost_source == "estimated"


def test_unknown_model_has_no_cost_estimate(run_async):
    seen: list[LLMUsage] = []
    client = AnthropicApiClient("k", client=fake_sdk(parsed=Answer(**GOOD)), on_usage=seen.append)
    run_async(client.generate_structured("p", Answer, model="some-new-model"))
    assert seen[0].cost_usd is None and seen[0].cost_source == "unknown"


# ---- transient errors and retries --------------------------------------------------------


@pytest.mark.parametrize(
    "stdout",
    [
        envelope(is_error=True, result="API Error: 429 rate limit", api_error_status=429),
        envelope(is_error=True, result="boom", api_error_status=529),
        envelope(is_error=True, result="Overloaded, try later"),
    ],
)
def test_cli_rate_limit_and_server_errors_are_transient(cli, run_async, stdout):
    cli.proc = FakeProc(stdout=stdout.replace(b'"is_error": false', b'"is_error": true'))
    with pytest.raises(LLMTransientError):
        run_async(ClaudeCliClient().generate_structured("p", Answer))


def test_cli_ordinary_errors_are_not_transient(cli, run_async):
    cli.proc = FakeProc(stderr=b"unknown option --foo", returncode=1)
    with pytest.raises(ToolError) as info:
        run_async(ClaudeCliClient().generate_structured("p", Answer))
    assert not isinstance(info.value, LLMTransientError)


def test_cli_non_zero_exit_with_429_is_transient(cli, run_async):
    cli.proc = FakeProc(stdout=json.dumps({"api_error_status": 429}).encode(), returncode=1)
    with pytest.raises(LLMTransientError):
        run_async(ClaudeCliClient().generate_structured("p", Answer))


def api_error(cls, status, headers=None):
    request = httpx2.Request("POST", "https://example.test")
    response = httpx2.Response(status, request=request, headers=headers or {})
    return cls("error", response=response, body=None)


@pytest.mark.parametrize(
    ("cls", "status", "transient"),
    [
        (anthropic.RateLimitError, 429, True),
        (anthropic.InternalServerError, 500, True),
        (anthropic.InternalServerError, 529, True),
        (anthropic.BadRequestError, 400, False),
        (anthropic.AuthenticationError, 401, False),
    ],
)
def test_api_client_classifies_status_errors(run_async, cls, status, transient):
    client = AnthropicApiClient("k", client=fake_sdk(error=api_error(cls, status)))
    expected = LLMTransientError if transient else ToolError
    with pytest.raises(expected) as info:
        run_async(client.generate_structured("p", Answer))
    assert isinstance(info.value, LLMTransientError) is transient


def test_api_client_reads_retry_after_header(run_async):
    err = api_error(anthropic.RateLimitError, 429, {"retry-after": "7"})
    client = AnthropicApiClient("k", client=fake_sdk(error=err))
    with pytest.raises(LLMTransientError) as info:
        run_async(client.generate_structured("p", Answer))
    assert info.value.retry_after == 7.0


class Flaky:
    """Fails with the given errors, then succeeds."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = 0

    async def generate_structured(self, prompt, schema, *, model=None):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return schema(**GOOD)


def retrying(inner, **kw):
    delays: list[float] = []

    async def sleep(seconds):
        delays.append(seconds)

    client = RetryingLLMClient(inner, sleep=sleep, jitter=lambda: 1.0, **kw)
    return client, delays


def test_one_429_does_not_fail_the_call(run_async):
    flaky = Flaky(LLMTransientError("429"))
    client, delays = retrying(flaky, base_delay=2.0)

    assert run_async(client.generate_structured("p", Answer)) == Answer(**GOOD)
    assert flaky.calls == 2 and delays == [2.0]


def test_backoff_grows_exponentially_and_is_capped(run_async):
    flaky = Flaky(*[LLMTransientError("503")] * 4)
    client, delays = retrying(flaky, max_retries=4, base_delay=2.0, max_delay=10.0)

    run_async(client.generate_structured("p", Answer))

    assert delays == [2.0, 4.0, 8.0, 10.0]  # 16 capped to 10


def test_jitter_spreads_waits_between_half_and_full(run_async):
    flaky = Flaky(LLMTransientError("429"))
    delays: list[float] = []

    async def sleep(seconds):
        delays.append(seconds)

    client = RetryingLLMClient(flaky, sleep=sleep, jitter=lambda: 0.0, base_delay=4.0)
    run_async(client.generate_structured("p", Answer))

    assert delays == [2.0]  # half of 4s when jitter is 0


def test_retry_after_from_the_server_wins(run_async):
    flaky = Flaky(LLMTransientError("429", retry_after=9.0))
    client, delays = retrying(flaky, base_delay=2.0, max_delay=30.0)

    run_async(client.generate_structured("p", Answer))

    assert delays == [9.0]


def test_gives_up_after_max_retries(run_async):
    flaky = Flaky(*[LLMTransientError("429")] * 10)
    client, delays = retrying(flaky, max_retries=2)

    with pytest.raises(LLMTransientError, match="giving up after 2 retries"):
        run_async(client.generate_structured("p", Answer))

    assert flaky.calls == 3 and len(delays) == 2


def test_non_transient_errors_are_not_retried(run_async):
    flaky = Flaky(ToolError("bad request"))
    client, delays = retrying(flaky)

    with pytest.raises(ToolError, match="bad request"):
        run_async(client.generate_structured("p", Answer))

    assert flaky.calls == 1 and delays == []


def test_cli_calls_skip_the_assistant_setup_they_do_not_use(cli, run_async):
    cli.proc = FakeProc(stdout=envelope(structured_output=GOOD))
    run_async(ClaudeCliClient().generate_structured("p", Answer))
    args = cli.calls[0][0]
    assert args[args.index("--tools") + 1] == ""  # no built-in tool definitions
    for flag in ("--system-prompt", "--disable-slash-commands", "--strict-mcp-config"):
        assert flag in args
    assert args[args.index("--setting-sources") + 1] == ""
