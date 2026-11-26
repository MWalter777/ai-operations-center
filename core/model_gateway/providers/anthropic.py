"""Anthropic Claude provider: raw HTTP calls to the Messages API via httpx."""

import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..base import (
    ModelProvider,
    ProviderAuthenticationError,
    ProviderBadRequestError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderRefusalError,
    ProviderTimeoutError,
)
from ..schemas import GenerateRequest, GenerateResponse, Message, Role, StreamEvent, ToolCall, Usage
from ._http import open_stream, parse_json_line, sse_events

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.anthropic.com"
API_VERSION = "2026-10-21"
DEFAULT_TIMEOUT_SECONDS = 180.0
CONNECT_TIMEOUT_SECONDS = 10.0

# Server-side refusal fallback: if the model's safety classifiers decline a
# request, the API re-runs it on a recommended fallback model in the same call.
# Only these models accept the "default" form; others (e.g. Haiku) reject it.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = frozenset(
    {"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
)

_STOP_REASONS = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
}
_MAX_ERROR_DETAIL = 300


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _env_timeout() -> float:
    raw = os.getenv("ANTHROPIC_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
        if value <= 0:
            raise ValueError
        return value
    except ValueError:
        logger.warning(
            "Ignoring invalid ANTHROPIC_TIMEOUT_SECONDS=%r; using %ss", raw, DEFAULT_TIMEOUT_SECONDS
        )
        return DEFAULT_TIMEOUT_SECONDS


class AnthropicProvider(ModelProvider):
    """Calls ``POST {base_url}/v1/messages``.

    Configuration (constructor arguments win over environment variables):
    ``ANTHROPIC_API_KEY``, ``ANTHROPIC_BASE_URL``, ``ANTHROPIC_TIMEOUT_SECONDS``,
    ``ANTHROPIC_REFUSAL_FALLBACK``. ``transport`` exists so tests can mock HTTP.
    """

    name = "anthropic"
    supports_tools = True
    label = "Anthropic Claude"
    kind = "cloud"
    suggested_models = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-1")
    required_env = ("ANTHROPIC_API_KEY",)
    notes = "Messages API with native tool use. Billed per token by Anthropic."

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        refusal_fallback: bool | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("ANTHROPIC_API_KEY")
        self.base_url = (base_url or os.getenv("ANTHROPIC_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout if timeout is not None else _env_timeout()
        self.refusal_fallback = (
            refusal_fallback
            if refusal_fallback is not None
            else _env_flag("ANTHROPIC_REFUSAL_FALLBACK", True)
        )
        self._transport = transport

    def __repr__(self) -> str:  # never include the key
        return f"AnthropicProvider(base_url={self.base_url!r}, configured={self.is_configured})"

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    @staticmethod
    def build_payload(request: GenerateRequest) -> dict[str, Any]:
        """Map the gateway contract to the Messages API body.

        - System messages are joined into the top-level ``system`` field.
        - ``temperature`` is not sent: API version 2026-10-21 rejects sampling
          parameters on every model (and Claude 4.7+ rejects them on any version).
        - ``response_format=json`` has no request flag here; JSON output is driven
          by the prompt and callers parse/validate the result.
        """
        system = "\n\n".join(m.content for m in request.messages if m.role == Role.SYSTEM)
        payload: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "messages": [
                AnthropicProvider._message(m) for m in request.messages if m.role != Role.SYSTEM
            ],
        }
        if system:
            payload["system"] = system
        if request.tools:
            # Claude only *requests* calls; the application validates and runs them.
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in request.tools
            ]
            # One call per turn: tool calls are executed strictly sequentially.
            payload["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
        return payload

    @staticmethod
    def _message(message: Message) -> dict[str, Any]:
        if message.role == Role.TOOL:
            # Tool results go back as a user turn of tool_result blocks.
            return {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": r.tool_call_id,
                        "content": r.content,
                        **({"is_error": True} if r.is_error else {}),
                    }
                    for r in message.tool_results
                ],
            }
        if message.role == Role.ASSISTANT and message._provider_content is not None:
            # Replay Claude's own turn verbatim (keeps thinking blocks and signatures).
            return {"role": "assistant", "content": message._provider_content}
        if message.tool_calls:
            blocks: list[dict[str, Any]] = [{"type": "text", "text": message.content}] if message.content else []
            blocks += [
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                for c in message.tool_calls
            ]
            return {"role": message.role.value, "content": blocks}
        return {"role": message.role.value, "content": message.content}

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        if not self.is_configured:
            raise ProviderNotConfiguredError("ANTHROPIC_API_KEY is not set.", provider=self.name)

        payload = self.build_payload(request)
        headers = {
            "x-api-key": self._api_key or "",
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }
        if self.refusal_fallback and request.model in FALLBACK_MODELS:
            payload["fallbacks"] = "default"
            headers["anthropic-beta"] = FALLBACK_BETA

        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                timeout=httpx.Timeout(self.timeout, connect=CONNECT_TIMEOUT_SECONDS),
                transport=self._transport,
            ) as client:
                response = await client.post("/v1/messages", json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                f"Anthropic API did not respond within {self.timeout:g}s.", provider=self.name
            ) from exc
        except httpx.HTTPError as exc:
            # Message names only the exception type: no URL params, no headers.
            raise ProviderError(
                f"Could not reach the Anthropic API ({type(exc).__name__}).", provider=self.name
            ) from exc

        if response.status_code >= 400:
            raise self._http_error(response)
        return self._parse_success(response, request)

    supports_streaming = True

    async def stream(self, request: GenerateRequest) -> AsyncIterator[StreamEvent]:
        """Messages API with ``stream: true`` (text only; thinking deltas are skipped).

        The server-side refusal fallback is not requested here: a refusal ends the
        stream with ProviderRefusalError instead of switching models mid-answer."""
        if not self.is_configured:
            raise ProviderNotConfiguredError("ANTHROPIC_API_KEY is not set.", provider=self.name)
        payload = {**self.build_payload(request), "stream": True}
        headers = {
            "x-api-key": self._api_key or "",
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }
        parts: list[str] = []
        usage_raw: dict[str, Any] = {}
        model: object = None
        message_id: object = None
        stop_reason: object = None
        stop_details: dict[str, Any] = {}
        async with open_stream(
            provider=self.name,
            label="the Anthropic API",
            base_url=self.base_url,
            path="/v1/messages",
            payload=payload,
            headers=headers,
            timeout=self.timeout,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            transport=self._transport,
            on_error=self._http_error,
        ) as response:
            async for event, data in sse_events(response):
                if event == "ping":
                    continue
                body = parse_json_line(self.name, "Anthropic", data)
                kind = body.get("type", event)
                if kind == "error":
                    error = body.get("error") if isinstance(body.get("error"), dict) else {}
                    raise ProviderError(
                        f"Anthropic stream error ({error.get('type', 'unknown')}): "
                        f"{str(error.get('message', ''))[:_MAX_ERROR_DETAIL]}",
                        provider=self.name,
                    )
                if kind == "message_start":
                    message = body.get("message") if isinstance(body.get("message"), dict) else {}
                    model, message_id = message.get("model"), message.get("id")
                    if isinstance(message.get("usage"), dict):
                        usage_raw.update(message["usage"])
                elif kind == "content_block_delta":
                    delta = body.get("delta") if isinstance(body.get("delta"), dict) else {}
                    if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str) and delta["text"]:
                        parts.append(delta["text"])
                        yield StreamEvent(type="delta", text=delta["text"])
                elif kind == "message_delta":
                    delta = body.get("delta") if isinstance(body.get("delta"), dict) else {}
                    stop_reason = delta.get("stop_reason") or stop_reason
                    if isinstance(delta.get("stop_details"), dict):
                        stop_details = delta["stop_details"]
                    if isinstance(body.get("usage"), dict):
                        usage_raw.update({k: v for k, v in body["usage"].items() if v is not None})
                elif kind == "message_stop":
                    break
        if stop_reason == "refusal":
            raise ProviderRefusalError(
                f"The model declined the request (category: {stop_details.get('category') or 'unspecified'}).",
                provider=self.name,
            )
        content = "".join(parts)
        if not content:
            raise ProviderInvalidResponseError(
                f"Anthropic response contained no text content (stop_reason: {stop_reason}).", provider=self.name
            )
        usage, usage_metadata = self._parse_usage(usage_raw)
        metadata = {"id": message_id, "stop_reason": stop_reason, "ignored_parameters": ["temperature"], **usage_metadata}
        yield StreamEvent(type="done", response=GenerateResponse(
            provider=self.name,
            model=model if isinstance(model, str) and model else request.model,
            content=content,
            usage=usage,
            finish_reason=_STOP_REASONS.get(stop_reason, stop_reason),
            metadata={k: v for k, v in metadata.items() if v is not None},
        ))

    def _http_error(self, response: httpx.Response) -> ProviderError | ProviderNotConfiguredError:
        status = response.status_code
        error_type, detail = "", ""
        try:
            error = response.json().get("error") or {}
            error_type = str(error.get("type") or "")
            detail = str(error.get("message") or "")[:_MAX_ERROR_DETAIL]
        except (ValueError, AttributeError):
            pass

        request_id = response.headers.get("request-id")
        suffix = f" (request id: {request_id})" if request_id else ""
        detail_part = f": {detail}" if detail else ""
        label = f"HTTP {status} {error_type}" if error_type else f"HTTP {status}"

        if status in (401, 403):
            # Deliberately no upstream detail: nothing about the credential is echoed.
            return ProviderAuthenticationError(
                f"Anthropic rejected the API key or its permissions (HTTP {status}).{suffix}",
                provider=self.name,
            )
        if status == 402:
            return ProviderNotConfiguredError(
                f"Anthropic account billing problem (HTTP 402){detail_part}{suffix}",
                provider=self.name,
            )
        if status == 429:
            return ProviderRateLimitError(
                f"Anthropic rate limit exceeded{detail_part}{suffix}",
                provider=self.name,
                retry_after=response.headers.get("retry-after"),
            )
        if status in (400, 404, 413, 422):
            return ProviderBadRequestError(
                f"Anthropic rejected the request ({label}){detail_part}{suffix}",
                provider=self.name,
            )
        if status == 529:
            return ProviderError(f"Anthropic API is overloaded (HTTP 529).{suffix}", provider=self.name)
        return ProviderError(
            f"Anthropic API error ({label}){detail_part}{suffix}", provider=self.name
        )

    def _parse_success(self, response: httpx.Response, request: GenerateRequest) -> GenerateResponse:
        request_id = response.headers.get("request-id")
        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderInvalidResponseError(
                "Anthropic returned a non-JSON response.", provider=self.name
            ) from exc
        if not isinstance(body, dict) or not isinstance(body.get("content"), list):
            raise ProviderInvalidResponseError(
                "Anthropic response is missing the 'content' list.", provider=self.name
            )

        stop_reason = body.get("stop_reason")
        if stop_reason == "refusal":
            category = (body.get("stop_details") or {}).get("category")
            raise ProviderRefusalError(
                f"The model declined the request (category: {category or 'unspecified'}).",
                provider=self.name,
            )

        # Only text blocks carry the answer; thinking/fallback/other blocks are skipped.
        text = "".join(
            block["text"]
            for block in body["content"]
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        )
        tool_calls = self._parse_tool_calls(body["content"], stop_reason, request)
        if not text and not tool_calls:
            hint = (
                " The output hit max_tokens before any text; thinking tokens count toward "
                "max_tokens, so raise it."
                if stop_reason == "max_tokens"
                else ""
            )
            raise ProviderInvalidResponseError(
                f"Anthropic response contained no text content (stop_reason: {stop_reason}).{hint}",
                provider=self.name,
            )

        usage, usage_metadata = self._parse_usage(body.get("usage"))
        metadata: dict[str, Any] = {
            "id": body.get("id"),
            "request_id": request_id,
            "stop_reason": stop_reason,
            "ignored_parameters": ["temperature"],
            **usage_metadata,
        }
        if any(isinstance(b, dict) and b.get("type") == "fallback" for b in body["content"]):
            metadata["fallback_used"] = True

        model = body.get("model")
        result = GenerateResponse(
            provider=self.name,
            model=model if isinstance(model, str) and model else request.model,
            content=text,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=_STOP_REASONS.get(stop_reason, stop_reason),
            metadata={k: v for k, v in metadata.items() if v is not None},
        )
        if tool_calls:
            # Kept privately so the next turn can replay the exact content blocks.
            result._provider_content = [b for b in body["content"] if isinstance(b, dict)]
        return result

    def _parse_tool_calls(
        self, content: list[Any], stop_reason: object, request: GenerateRequest
    ) -> list[ToolCall]:
        blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
        if not blocks:
            return []
        if not request.tools:
            raise ProviderInvalidResponseError(
                "Anthropic returned a tool call although no tools were offered.", provider=self.name
            )
        if stop_reason == "max_tokens":
            # A truncated tool input can still parse as a valid partial object: never run it.
            raise ProviderInvalidResponseError(
                "The tool call was cut off by max_tokens; it was not executed. Raise max_tokens.",
                provider=self.name,
            )
        calls = []
        for block in blocks:
            call_id, name, arguments = block.get("id"), block.get("name"), block.get("input")
            if not (isinstance(call_id, str) and call_id and isinstance(name, str) and name):
                raise ProviderInvalidResponseError(
                    "Anthropic returned a malformed tool call (missing id or name).", provider=self.name
                )
            if not isinstance(arguments, dict):
                raise ProviderInvalidResponseError(
                    f"Anthropic returned tool call '{call_id}' with non-object arguments.",
                    provider=self.name,
                )
            calls.append(ToolCall(id=call_id, name=name, arguments=arguments))
        return calls

    def _parse_usage(self, raw: object) -> tuple[Usage, dict[str, Any]]:
        """Normalize usage; tolerate bad data rather than fail an already-paid call."""

        def count(key: str) -> int | None:
            value = raw.get(key) if isinstance(raw, dict) else None
            return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

        input_tokens, output_tokens = count("input_tokens"), count("output_tokens")
        if input_tokens is None or output_tokens is None:
            logger.warning("Anthropic response had missing or invalid usage: %r", raw)
            return Usage(), {"usage_invalid": True}

        cache_write = count("cache_creation_input_tokens") or 0
        cache_read = count("cache_read_input_tokens") or 0
        # Anthropic's input_tokens excludes cached tokens; the gateway reports the
        # total input processed and keeps the breakdown in metadata.
        return (
            Usage(input_tokens=input_tokens + cache_write + cache_read, output_tokens=output_tokens),
            {
                "cache_creation_input_tokens": cache_write or None,
                "cache_read_input_tokens": cache_read or None,
            },
        )
