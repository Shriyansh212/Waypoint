"""Shared HTTP plumbing for the data tools: timeouts, retries, error types.

Error messages never include the request URL or params, because Geoapify takes its key
as a query parameter.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import SecretStr

from app.config import Settings, get_settings

TIMEOUT = httpx.Timeout(10.0, connect=5.0)
RETRIES = 2  # so up to 3 attempts in total
BACKOFF_SECONDS = 0.5  # doubled each retry; tests set this to 0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


class ToolError(Exception):
    """Base class for every failure raised by the data tools."""


class MissingApiKeyError(ToolError):
    pass


class ProviderError(ToolError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFoundError(ToolError):
    pass


def now() -> datetime:
    return datetime.now(UTC)


def require_key(secret: SecretStr, env_name: str) -> str:
    key = secret.get_secret_value()
    if not key:
        raise MissingApiKeyError(f"{env_name} is not set")
    return key


def resolve_settings(settings: Settings | None) -> Settings:
    return settings or get_settings()


@asynccontextmanager
async def client_scope(
    client: httpx.AsyncClient | None, settings: Settings
) -> AsyncIterator[httpx.AsyncClient]:
    """Yield the caller's client, or a short-lived one if none was given."""
    if client is not None:
        yield client
        return
    async with httpx.AsyncClient(
        timeout=TIMEOUT,
        headers={"User-Agent": settings.http_user_agent},
        follow_redirects=True,
    ) as owned:
        yield owned


async def request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    label: str,
    params: dict[str, Any] | None = None,
    json: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
) -> Any:
    """Send a request and return decoded JSON.

    Retries transport errors, timeouts, 429 and 5xx up to RETRIES times with exponential
    backoff. Any other non-2xx status fails immediately.
    """
    failure: ProviderError | None = None
    for attempt in range(RETRIES + 1):
        try:
            response = await client.request(
                method,
                url,
                params=params,
                json=json,
                headers=headers,
                timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
            )
        except httpx.TransportError as exc:  # includes timeouts
            failure = ProviderError(f"{label}: {type(exc).__name__}")
        else:
            if response.is_success:
                try:
                    return response.json()
                except ValueError as exc:
                    raise ProviderError(f"{label}: response was not JSON") from exc
            detail = response.text[:200].replace("\n", " ")
            failure = ProviderError(
                f"{label}: HTTP {response.status_code} {detail}", status=response.status_code
            )
            if response.status_code not in RETRY_STATUSES:
                raise failure
        if attempt < RETRIES:
            await asyncio.sleep(BACKOFF_SECONDS * 2**attempt)
    assert failure is not None
    raise failure
