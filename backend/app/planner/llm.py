"""Pluggable structured-output LLM layer.

Planner nodes depend only on `LLMClient`. Locally that is the authenticated `claude` CLI
(no API key); in deployment it is the Anthropic Messages API. Both report token usage to an
optional sink and raise `LLMTransientError` for rate limits and server errors, which the
retrying wrapper that `create_llm_client` adds will back off and retry.
"""

import asyncio
import inspect
import json
import logging
import random
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Literal, Protocol, TypeVar

import anthropic
import httpx
from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings
from app.planner.pricing import estimate_cost
from app.tools._http import ToolError, require_key

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

CLI_TIMEOUT_SECONDS = 120.0
# Every prompt we send is self-contained, so the CLI does not need its own coding-assistant
# setup: its default system prompt, tool definitions, skills, MCP servers and settings add about
# 80,000 tokens and 3 to 4 seconds to each call. Measured on one short call: 6.9 s and 84k tokens
# before, 2.9 s and 1.4k tokens after.
CLI_LEAN_FLAGS = (
    "--system-prompt",
    "Follow the instructions in the user's message and reply in the requested format.",
    "--tools",
    "",
    "--disable-slash-commands",
    "--strict-mcp-config",
    "--setting-sources",
    "",
)
# A request for this model means "the quick tier": on a reasoning model (Groq's gpt-oss) that is
# low reasoning effort, which turns a multi-second think into a short one.
FAST_MODEL = "claude-haiku-5-5"
DEFAULT_API_MODEL = "claude-sonnet-5-5"
API_MAX_TOKENS = 16000

# The graph sets this to the running node's name so usage can be attributed per node.
current_node: ContextVar[str] = ContextVar("llm_current_node", default="")


class LLMTransientError(ToolError):
    """A rate limit or server error: worth retrying after a pause."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class LLMUsage(BaseModel):
    node: str = ""
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    cost_usd: float | None = None
    cost_source: Literal["reported", "estimated", "unknown"] = "unknown"
    duration_ms: int | None = None


UsageSink = Callable[[LLMUsage], Awaitable[None] | None]


class LLMClient(Protocol):
    async def generate_structured(
        self, prompt: str, schema: type[T], *, model: str | None = None
    ) -> T:
        """Return `prompt`'s answer as a validated instance of `schema`.

        `model` picks the Claude model for this call (e.g. a cheap one for parsing and a
        stronger one for picking); None means the client's default.
        """
        ...


async def _report(sink: UsageSink | None, usages: list[LLMUsage]) -> None:
    if sink is None:
        return
    for usage in usages:
        usage.node = current_node.get()
        result = sink(usage)
        if inspect.isawaitable(result):
            await result


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


TRANSIENT_STATUSES = frozenset({408, 429, 500, 502, 503, 504, 529})
_TRANSIENT_TEXT = re.compile(
    r"rate.?limit|overloaded|too many requests|\b(?:429|500|502|503|504|529)\b"
    r"|temporarily unavailable|internal server error",
    re.IGNORECASE,
)


def _is_transient_cli(status: object, text: str) -> bool:
    return (isinstance(status, int) and status in TRANSIENT_STATUSES) or bool(
        _TRANSIENT_TEXT.search(text)
    )


class ClaudeCliClient:
    """Runs `claude -p` and reads its JSON envelope. The prompt goes over stdin, not argv,
    because Windows caps a command line at 8,191 characters."""

    def __init__(
        self,
        cli_path: str = "claude",
        timeout: float = CLI_TIMEOUT_SECONDS,
        on_usage: UsageSink | None = None,
    ) -> None:
        self._cli_path = cli_path
        self._timeout = timeout
        self._on_usage = on_usage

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
            *CLI_LEAN_FLAGS,
        ]
        if model:
            args += ["--model", model]
        started = time.monotonic()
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
            err = stderr.decode("utf-8", errors="replace").strip()
            out = stdout.decode("utf-8", errors="replace").strip()
            detail = err or out
            status = None
            try:  # the CLI often reports an API failure as JSON on stdout
                status = json.loads(out).get("api_error_status")
            except (ValueError, AttributeError):
                pass
            message = f"claude CLI exited with code {proc.returncode}: {detail[:1000]}"
            if _is_transient_cli(status, detail):
                raise LLMTransientError(message)
            raise ToolError(message)

        elapsed_ms = int((time.monotonic() - started) * 1000)
        result, usages = self._parse(stdout, schema, model, elapsed_ms)
        await _report(self._on_usage, usages)
        return result

    @staticmethod
    def _parse(
        stdout: bytes, schema: type[T], requested_model: str | None, elapsed_ms: int
    ) -> tuple[T, list[LLMUsage]]:
        try:
            envelope = json.loads(stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ToolError(f"claude CLI returned non-JSON output: {exc}") from exc
        if not isinstance(envelope, dict):
            raise ToolError("claude CLI returned an unexpected JSON envelope")
        if envelope.get("is_error"):
            text = str(envelope.get("result"))
            message = f"claude CLI reported an error: {text[:1000]}"
            if _is_transient_cli(envelope.get("api_error_status"), text):
                raise LLMTransientError(message)
            raise ToolError(message)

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
            parsed = schema.model_validate(payload)
        except ValidationError as exc:
            raise ToolError(f"claude CLI output does not match {schema.__name__}: {exc}") from exc
        return parsed, _cli_usages(envelope, requested_model, elapsed_ms)


def _cli_usages(envelope: dict, requested_model: str | None, elapsed_ms: int) -> list[LLMUsage]:
    """One LLMUsage per model the call used. The CLI's own cost is a list-price figure and
    includes Claude Code's built-in system prompt, which is large (tens of thousands of cached
    tokens per call)."""
    duration = envelope.get("duration_ms")
    duration = duration if isinstance(duration, int) else elapsed_ms
    per_model = envelope.get("modelUsage")
    if isinstance(per_model, dict) and per_model:
        return [
            LLMUsage(
                model=name,
                input_tokens=int(u.get("inputTokens", 0)),
                output_tokens=int(u.get("outputTokens", 0)),
                cache_read_tokens=int(u.get("cacheReadInputTokens", 0)),
                cache_creation_tokens=int(u.get("cacheCreationInputTokens", 0)),
                cost_usd=u.get("costUSD"),
                cost_source="reported" if u.get("costUSD") is not None else "unknown",
                duration_ms=duration,
            )
            for name, u in per_model.items()
        ]
    usage = envelope.get("usage") or {}
    cost = envelope.get("total_cost_usd")
    return [
        LLMUsage(
            model=requested_model or "unknown",
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            cache_read_tokens=int(usage.get("cache_read_input_tokens", 0)),
            cache_creation_tokens=int(usage.get("cache_creation_input_tokens", 0)),
            cost_usd=cost,
            cost_source="reported" if cost is not None else "unknown",
            duration_ms=duration,
        )
    ]


def _retry_after(exc: anthropic.APIStatusError) -> float | None:
    try:
        return float(exc.response.headers.get("retry-after"))
    except (TypeError, ValueError):
        return None


class AnthropicApiClient:
    """Anthropic Messages API with schema-constrained structured output."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_API_MODEL,
        client: anthropic.AsyncAnthropic | None = None,
        on_usage: UsageSink | None = None,
    ) -> None:
        self._model = model
        # max_retries=0: the SDK would otherwise retry on its own and multiply with the
        # RetryingLLMClient wrapper. One retry layer keeps the behaviour predictable.
        self._client = client or anthropic.AsyncAnthropic(api_key=api_key, max_retries=0)
        self._on_usage = on_usage

    async def generate_structured(
        self, prompt: str, schema: type[T], *, model: str | None = None
    ) -> T:
        used_model = model or self._model
        started = time.monotonic()
        try:
            response = await self._client.messages.parse(
                model=used_model,
                max_tokens=API_MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
                output_format=schema,
            )
        except anthropic.RateLimitError as exc:
            raise LLMTransientError(
                f"Anthropic API rate limited: {exc}", _retry_after(exc)
            ) from exc
        except anthropic.APIStatusError as exc:
            message = f"Anthropic API call failed: {exc}"
            if exc.status_code in TRANSIENT_STATUSES or exc.status_code >= 500:
                raise LLMTransientError(message, _retry_after(exc)) from exc
            raise ToolError(message) from exc
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise LLMTransientError(f"Anthropic API connection failed: {exc}") from exc
        except anthropic.APIError as exc:
            raise ToolError(f"Anthropic API call failed: {exc}") from exc

        usage = response.usage
        counts = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_input_tokens or 0,
            "cache_creation_tokens": usage.cache_creation_input_tokens or 0,
        }
        cost = estimate_cost(used_model, **counts)
        await _report(
            self._on_usage,
            [
                LLMUsage(
                    model=used_model,
                    cost_usd=cost,
                    cost_source="estimated" if cost is not None else "unknown",
                    duration_ms=int((time.monotonic() - started) * 1000),
                    **counts,
                )
            ],
        )

        if response.parsed_output is None:
            raise ToolError(
                f"Anthropic API returned no structured output (stop_reason={response.stop_reason})"
            )
        return response.parsed_output


OPENAI_COMPAT_BASE_URLS = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}
OPENAI_COMPAT_DEFAULT_MODELS = {
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-2.5-flash",
}
OPENAI_COMPAT_TIMEOUT_SECONDS = 120.0
# Groq models that take `reasoning_effort` (the quick tier asks for "low").
REASONING_EFFORT_MODELS = ("openai/gpt-oss",)


class OpenAICompatClient:
    """Groq or Gemini through their OpenAI-compatible chat endpoint, in JSON mode.

    The per-call `model` hint is a Claude model name and is ignored: these providers run one
    configured model. The schema is embedded in the prompt and the reply validated against it.
    """

    def __init__(
        self,
        provider: str,
        api_key: str,
        model: str | None = None,
        on_usage: UsageSink | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._provider = provider
        if model and model.lower().startswith("claude"):
            logger.warning(
                "LLM_MODEL=%s is a Claude model, which %s does not serve; using the default",
                model,
                provider,
            )
            model = None
        self._model = model or OPENAI_COMPAT_DEFAULT_MODELS[provider]
        self._url = OPENAI_COMPAT_BASE_URLS[provider] + "/chat/completions"
        # Several keys may be given, comma-separated. Calls rotate through them, and a key that
        # is rate limited or rejected hands the same request to the next one.
        self._api_keys = [k.strip() for k in re.split(r"[,\s]+", api_key) if k.strip()]
        self._next_key = 0
        self._on_usage = on_usage
        self._http = http or httpx.AsyncClient(timeout=OPENAI_COMPAT_TIMEOUT_SECONDS)

    def resolve_model(self, requested: str | None = None) -> str:
        """The model to send. Callers name Claude models ("claude-haiku-5-5" for the quick tier,
        "claude-sonnet-5-5" for the strong one); Groq and Gemini do not have those, so every
        call runs on the one model configured for this provider, whatever was asked for."""
        return self._model

    def _supports_low_effort(self) -> bool:
        # `reasoning_effort` is only understood by reasoning models; others reject the field.
        return self._provider == "groq" and self._model.startswith(REASONING_EFFORT_MODELS)

    async def _post(self, body: dict) -> httpx.Response:
        count = len(self._api_keys)
        start = self._next_key
        self._next_key = (start + 1) % count
        response: httpx.Response | None = None
        for offset in range(count):
            index = (start + offset) % count
            try:
                response = await self._http.post(
                    self._url,
                    json=body,
                    headers={"Authorization": f"Bearer {self._api_keys[index]}"},
                )
            except httpx.HTTPError as exc:  # includes timeouts
                raise LLMTransientError(f"{self._provider} API connection failed: {exc}") from exc
            if response.status_code not in (401, 403, 429):
                return response
            logger.warning(
                "%s key %d/%d returned %d; trying the next key",
                self._provider,
                index + 1,
                count,
                response.status_code,
            )
        assert response is not None
        return response

    async def generate_structured(
        self, prompt: str, schema: type[T], *, model: str | None = None
    ) -> T:
        started = time.monotonic()
        instruction = (
            f"{prompt}\n\nRespond with a single JSON object that conforms to this JSON Schema, "
            f"and nothing else:\n{json.dumps(schema.model_json_schema())}"
        )
        body = {
            "model": self.resolve_model(model),
            "messages": [{"role": "user", "content": instruction}],
            "response_format": {"type": "json_object"},
        }
        if model == FAST_MODEL and self._supports_low_effort():
            body["reasoning_effort"] = "low"
        response = await self._post(body)

        if response.status_code >= 400:
            message = f"{self._provider} API call failed ({response.status_code}): "
            message += response.text[:500]
            if response.status_code in TRANSIENT_STATUSES:
                try:
                    retry_after = float(response.headers.get("retry-after"))
                except (TypeError, ValueError):
                    retry_after = None
                raise LLMTransientError(message, retry_after)
            raise ToolError(message)

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            parsed = schema.model_validate(json.loads(_strip_fences(content)))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            # ValueError covers bad JSON and pydantic's ValidationError.
            raise ToolError(
                f"{self._provider} output does not match {schema.__name__}: {exc}"
            ) from exc

        usage = data.get("usage") or {}
        await _report(
            self._on_usage,
            [
                LLMUsage(
                    model=self._model,
                    input_tokens=int(usage.get("prompt_tokens", 0)),
                    output_tokens=int(usage.get("completion_tokens", 0)),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            ],
        )
        return parsed


class RetryingLLMClient:
    """Retries `LLMTransientError` with exponential backoff and jitter.

    A single 429 or 5xx should cost a few seconds, not the whole trip. The wait is
    base * 2^attempt (capped at `max_delay`), randomised to between half and all of that so
    parallel callers do not retry in lockstep; a server-sent retry-after wins when present.
    Other errors are never retried.
    """

    def __init__(
        self,
        inner: LLMClient,
        *,
        max_retries: int = 4,
        base_delay: float = 2.0,
        max_delay: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.inner = inner
        self._max_retries = max_retries
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._sleep = sleep
        self._jitter = jitter

    async def generate_structured(
        self, prompt: str, schema: type[T], *, model: str | None = None
    ) -> T:
        attempt = 0
        while True:
            try:
                return await self.inner.generate_structured(prompt, schema, model=model)
            except LLMTransientError as exc:
                if attempt >= self._max_retries:
                    raise LLMTransientError(
                        f"giving up after {attempt} retries: {exc}", exc.retry_after
                    ) from exc
                backoff = min(self._max_delay, self._base_delay * 2**attempt)
                delay = backoff * (0.5 + 0.5 * self._jitter())
                if exc.retry_after is not None:
                    delay = min(max(exc.retry_after, 0.0), self._max_delay)
                attempt += 1
                logger.warning(
                    "llm transient error (retry %d/%d in %.1fs): %s",
                    attempt,
                    self._max_retries,
                    delay,
                    exc,
                )
                await self._sleep(delay)


def create_llm_client(
    settings: Settings | None = None, on_usage: UsageSink | None = None
) -> LLMClient:
    settings = settings or get_settings()
    inner: LLMClient
    if settings.llm_provider == "anthropic":
        key = require_key(settings.anthropic_api_key, "ANTHROPIC_API_KEY")
        inner = AnthropicApiClient(key, on_usage=on_usage)
    elif settings.llm_provider == "groq":
        key = require_key(settings.groq_api_key, "GROQ_API_KEY")
        inner = OpenAICompatClient("groq", key, settings.llm_model or None, on_usage)
    elif settings.llm_provider == "gemini":
        key = require_key(settings.gemini_api_key, "GEMINI_API_KEY")
        inner = OpenAICompatClient("gemini", key, settings.llm_model or None, on_usage)
    else:
        inner = ClaudeCliClient(settings.claude_cli_path, on_usage=on_usage)
    return RetryingLLMClient(
        inner,
        max_retries=settings.llm_max_retries,
        base_delay=settings.llm_retry_base_seconds,
        max_delay=settings.llm_retry_max_seconds,
    )
