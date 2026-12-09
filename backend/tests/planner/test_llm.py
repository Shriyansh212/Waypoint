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
    create_llm_client,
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
        return_value=SimpleNamespace(parsed_output=parsed, stop_reason=stop_reason),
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
    with pytest.raises(ToolError, match="Anthropic API call failed"):
        run_async(client.generate_structured("p", Answer))


# ---- factory ---------------------------------------------------------------------


def test_factory_defaults_to_cli():
    client = create_llm_client(Settings(_env_file=None))
    assert isinstance(client, ClaudeCliClient)


def test_factory_passes_cli_path():
    client = create_llm_client(Settings(_env_file=None, claude_cli_path="C:/x/claude.cmd"))
    assert client._cli_path == "C:/x/claude.cmd"


def test_factory_anthropic_requires_key():
    with pytest.raises(MissingApiKeyError, match="ANTHROPIC_API_KEY"):
        create_llm_client(Settings(_env_file=None, llm_provider="anthropic", anthropic_api_key=""))


def test_factory_anthropic_with_key():
    settings = Settings(_env_file=None, llm_provider="anthropic", anthropic_api_key="sk-test")
    assert isinstance(create_llm_client(settings), AnthropicApiClient)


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
