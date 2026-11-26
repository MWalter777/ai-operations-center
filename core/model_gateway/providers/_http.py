"""Shared HTTP plumbing for providers that call a JSON API with httpx.

Errors never include request headers (API keys) or full URLs with secrets.
"""

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx

from ..base import (
    ModelGatewayError,
    ProviderAuthenticationError,
    ProviderBadRequestError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)

MAX_ERROR_DETAIL = 300


async def post_json(
    *,
    provider: str,
    label: str,
    base_url: str,
    path: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    connect_timeout: float,
    transport: httpx.AsyncBaseTransport | None,
    unreachable_hint: str = "",
) -> httpx.Response:
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout, connect=connect_timeout),
            transport=transport,
        ) as client:
            return await client.post(path, json=payload, headers=headers)
    except httpx.ConnectError as exc:
        raise ProviderUnavailableError(
            f"Could not connect to {label}.{(' ' + unreachable_hint) if unreachable_hint else ''}",
            provider=provider,
        ) from exc
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError(f"{label} did not respond within {timeout:g}s.", provider=provider) from exc
    except httpx.HTTPError as exc:
        raise ProviderError(f"Could not reach {label} ({type(exc).__name__}).", provider=provider) from exc


def error_detail(response: httpx.Response) -> str:
    """Best-effort upstream error message, truncated. Shapes: {"error": {"message"}} or {"error": "..."}."""
    try:
        body = response.json()
    except ValueError:
        return ""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        error = error.get("message")
    return str(error or "")[:MAX_ERROR_DETAIL]


def http_error(provider: str, label: str, response: httpx.Response) -> ModelGatewayError:
    status = response.status_code
    detail = error_detail(response)
    detail_part = f": {detail}" if detail else ""
    if status in (401, 403):
        # No upstream detail: nothing about the credential is echoed.
        return ProviderAuthenticationError(
            f"{label} rejected the API key or its permissions (HTTP {status}).", provider=provider
        )
    if status == 402:
        return ProviderNotConfiguredError(f"{label} account billing problem (HTTP 402){detail_part}", provider=provider)
    if status == 429:
        return ProviderRateLimitError(
            f"{label} rate limit exceeded{detail_part}",
            provider=provider,
            retry_after=response.headers.get("retry-after"),
        )
    if status in (400, 404, 413, 422):
        return ProviderBadRequestError(f"{label} rejected the request (HTTP {status}){detail_part}", provider=provider)
    return ProviderError(f"{label} error (HTTP {status}){detail_part}", provider=provider)


def json_body(provider: str, label: str, response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError as exc:
        raise ProviderInvalidResponseError(f"{label} returned a non-JSON response.", provider=provider) from exc
    if not isinstance(body, dict):
        raise ProviderInvalidResponseError(f"{label} returned an unexpected response.", provider=provider)
    return body


def token_count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


@asynccontextmanager
async def open_stream(
    *,
    provider: str,
    label: str,
    base_url: str,
    path: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    connect_timeout: float,
    transport: httpx.AsyncBaseTransport | None,
    on_error: Callable[[httpx.Response], ModelGatewayError],
    unreachable_hint: str = "",
) -> AsyncIterator[httpx.Response]:
    """POST and yield the streaming response. HTTP errors (read in full) become
    ``on_error(response)``; transport errors while connecting *or* while the body
    streams map like ``post_json``. ``timeout`` applies between received chunks."""
    try:
        async with httpx.AsyncClient(
            base_url=base_url, timeout=httpx.Timeout(timeout, connect=connect_timeout), transport=transport
        ) as client:
            async with client.stream("POST", path, json=payload, headers=headers) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise on_error(response)
                yield response
    except httpx.ConnectError as exc:
        raise ProviderUnavailableError(
            f"Could not connect to {label}.{(' ' + unreachable_hint) if unreachable_hint else ''}",
            provider=provider,
        ) from exc
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError(f"{label} stopped responding (no data for {timeout:g}s).", provider=provider) from exc
    except httpx.HTTPError as exc:
        raise ProviderError(f"Connection to {label} failed ({type(exc).__name__}).", provider=provider) from exc


async def sse_events(response: httpx.Response) -> AsyncIterator[tuple[str, str]]:
    """Server-sent events as (event, data); ``event`` is "message" when unnamed."""
    event, data = "message", []
    async for line in response.aiter_lines():
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        yield event, "\n".join(data)


def parse_json_line(provider: str, label: str, text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise ProviderInvalidResponseError(f"{label} sent a malformed stream chunk.", provider=provider) from exc
    if not isinstance(value, dict):
        raise ProviderInvalidResponseError(f"{label} sent an unexpected stream chunk.", provider=provider)
    return value
