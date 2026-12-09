"""Pluggable structured-output LLM layer.

Planner nodes depend only on `LLMClient`. Locally that is the authenticated `claude` CLI
(no API key); in deployment it is the Anthropic Messages API.
"""

import asyncio
import json
import logging
import shutil
from typing import Protocol, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings
from app.tools._http import ToolError, require_key

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

CLI_TIMEOUT_SECONDS = 120.0
DEFAULT_API_MODEL = "claude-sonnet-5-5"
API_MAX_TOKENS = 16000


class LLMClient(Protocol):
    async def generate_structured(
        self, prompt: str, schema: type[T], *, model: str | None = None
    ) -> T:
        """Return `prompt`'s answer as a validated instance of `schema`.

        `model` picks the Claude model for this call (e.g. a cheap one for parsing and a
        stronger one for picking); None means the client's default.
        """
        ...


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


class ClaudeCliClient:
    """Runs `claude -p` and reads its JSON envelope. The prompt goes over stdin, not argv,
    because Windows caps a command line at 8,191 characters."""

    def __init__(self, cli_path: str = "claude", timeout: float = CLI_TIMEOUT_SECONDS) -> None:
        self._cli_path = cli_path
        self._timeout = timeout

    async def generate_structured(
        self, prompt: str, schema: type[T], *, model: str | None = None
    ) -> T:
        # which() resolves Windows shims such as claude.cmd that create_subprocess_exec
        # cannot find by bare name.
        resolved = shutil.which(self._cli_path)
        if resolved is None:
            raise ToolError(
                f"claude CLI not found (looked for {self._cli_path!r}). Install it and run "
                "`claude` once to log in, or set CLAUDE_CLI_PATH / LLM_PROVIDER=anthropic."
            )

        args = [
            resolved,
            "-p",
            "--no-session-persistence",
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema.model_json_schema()),
        ]
        if model:
            args += ["--model", model]
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=prompt.encode("utf-8")), timeout=self._timeout
            )
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise ToolError(f"claude CLI timed out after {self._timeout:.0f}s") from None

        if proc.returncode != 0:
            detail = stderr.decode("utf-8", errors="replace").strip()
            if not detail:
                detail = stdout.decode("utf-8", errors="replace").strip()
            raise ToolError(f"claude CLI exited with code {proc.returncode}: {detail[:1000]}")

        return self._parse(stdout, schema)

    @staticmethod
    def _parse(stdout: bytes, schema: type[T]) -> T:
        try:
            envelope = json.loads(stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ToolError(f"claude CLI returned non-JSON output: {exc}") from exc
        if not isinstance(envelope, dict):
            raise ToolError("claude CLI returned an unexpected JSON envelope")
        if envelope.get("is_error"):
            raise ToolError(f"claude CLI reported an error: {str(envelope.get('result'))[:1000]}")

        payload = envelope.get("structured_output")
        if payload is None:
            result = envelope.get("result")
            if not isinstance(result, str) or not result.strip():
                raise ToolError("claude CLI envelope has neither structured_output nor result")
            try:
                payload = json.loads(_strip_fences(result))
            except json.JSONDecodeError as exc:
                raise ToolError(f"claude CLI result is not valid JSON: {exc}") from exc

        try:
            return schema.model_validate(payload)
        except ValidationError as exc:
            raise ToolError(f"claude CLI output does not match {schema.__name__}: {exc}") from exc


class AnthropicApiClient:
    """Anthropic Messages API with schema-constrained structured output."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_API_MODEL,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self._model = model
        self._client = client or anthropic.AsyncAnthropic(api_key=api_key)

    async def generate_structured(
        self, prompt: str, schema: type[T], *, model: str | None = None
    ) -> T:
        try:
            response = await self._client.messages.parse(
                model=model or self._model,
                max_tokens=API_MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
                output_format=schema,
            )
        except anthropic.APIError as exc:
            raise ToolError(f"Anthropic API call failed: {exc}") from exc

        if response.parsed_output is None:
            raise ToolError(
                f"Anthropic API returned no structured output (stop_reason={response.stop_reason})"
            )
        return response.parsed_output


def create_llm_client(settings: Settings | None = None) -> LLMClient:
    settings = settings or get_settings()
    if settings.llm_provider == "anthropic":
        key = require_key(settings.anthropic_api_key, "ANTHROPIC_API_KEY")
        return AnthropicApiClient(key)
    return ClaudeCliClient(settings.claude_cli_path)
