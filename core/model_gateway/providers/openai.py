"""OpenAI provider: raw HTTP calls to the Chat Completions API via httpx.

Supports text, JSON mode (``response_format: json_object``) and native
function calling. The application, not OpenAI, executes every tool call.
"""

import json
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..base import (
    ModelProvider,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderNotConfiguredError,
    ProviderRefusalError,
)
from ..schemas import GenerateRequest, GenerateResponse, Message, ResponseFormat, Role, StreamEvent, ToolCall, Usage
from ._http import http_error, json_body, open_stream, parse_json_line, post_json, sse_events, token_count

DEFAULT_BASE_URL = "https://api.openai.com"
DEFAULT_TIMEOUT_SECONDS = 180.0
_FINISH = {"stop": "stop", "length": "length", "tool_calls": "tool_calls", "content_filter": "content_filter"}


class OpenAIProvider(ModelProvider):
    """Configuration: ``OPENAI_API_KEY``, ``OPENAI_BASE_URL`` (any Chat
    Completions compatible endpoint), ``OPENAI_TIMEOUT_SECONDS``."""

    name = "openai"
    supports_tools = True
    label = "OpenAI"
    kind = "cloud"
    required_env = ("OPENAI_API_KEY",)
    notes = "Chat Completions API. Enter any model id your account can use."

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY")
        self.base_url = (base_url or os.getenv("OPENAI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout if timeout is not None else _env_float("OPENAI_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)
        self._transport = transport

    def __repr__(self) -> str:  # never include the key
        return f"OpenAIProvider(base_url={self.base_url!r}, configured={self.is_configured})"

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    @staticmethod
    def build_payload(request: GenerateRequest) -> dict[str, Any]:
        """Map the gateway contract to the Chat Completions body."""
        messages: list[dict[str, Any]] = []
        for m in request.messages:
            messages.extend(OpenAIProvider._messages(m))
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "temperature": request.temperature,
            "max_completion_tokens": request.max_tokens,
        }
        if request.response_format == ResponseFormat.JSON:
            payload["response_format"] = {"type": "json_object"}
        if request.tools:
            payload["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
                for t in request.tools
            ]
            payload["parallel_tool_calls"] = False  # one call at a time, executed sequentially
        return payload

    @staticmethod
    def _messages(message: Message) -> list[dict[str, Any]]:
        if message.role == Role.TOOL:
            # One "tool" message per result; failures are visible in the JSON content.
            return [{"role": "tool", "tool_call_id": r.tool_call_id, "content": r.content} for r in message.tool_results]
        if message.tool_calls:
            return [{
                "role": "assistant",
                "content": message.content or None,
                "tool_calls": [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                    for c in message.tool_calls
                ],
            }]
        return [{"role": message.role.value, "content": message.content}]

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        if not self.is_configured:
            raise ProviderNotConfiguredError("OPENAI_API_KEY is not set.", provider=self.name)
        response = await post_json(
            provider=self.name,
            label="the OpenAI API",
            base_url=self.base_url,
            path="/v1/chat/completions",
            payload=self.build_payload(request),
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
            timeout=self.timeout,
            connect_timeout=10.0,
            transport=self._transport,
        )
        if response.status_code >= 400:
            raise http_error(self.name, "OpenAI", response)
        return self._parse(json_body(self.name, "OpenAI", response), request)

    supports_streaming = True

    async def stream(self, request: GenerateRequest) -> AsyncIterator[StreamEvent]:
        """Chat Completions with ``stream: true`` (text/JSON only; usage in the last chunk)."""
        if not self.is_configured:
            raise ProviderNotConfiguredError("OPENAI_API_KEY is not set.", provider=self.name)
        payload = {**self.build_payload(request), "stream": True, "stream_options": {"include_usage": True}}
        parts: list[str] = []
        refusal = False
        finish: object = None
        model: object = None
        usage: dict[str, Any] = {}
        async with open_stream(
            provider=self.name,
            label="the OpenAI API",
            base_url=self.base_url,
            path="/v1/chat/completions",
            payload=payload,
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
            timeout=self.timeout,
            connect_timeout=10.0,
            transport=self._transport,
            on_error=lambda r: http_error(self.name, "OpenAI", r),
        ) as response:
            async for _, data in sse_events(response):
                if data.strip() == "[DONE]":
                    break
                chunk = parse_json_line(self.name, "OpenAI", data)
                if isinstance(chunk.get("error"), dict):
                    raise ProviderError(f"OpenAI error: {str(chunk['error'].get('message'))[:300]}", provider=self.name)
                model = chunk.get("model") or model
                if isinstance(chunk.get("usage"), dict):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    if not isinstance(choice, dict):
                        continue
                    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
                    if delta.get("refusal"):
                        refusal = True
                    text = delta.get("content")
                    if isinstance(text, str) and text:
                        parts.append(text)
                        yield StreamEvent(type="delta", text=text)
                    finish = choice.get("finish_reason") or finish
        content = "".join(parts)
        if refusal and not content:
            raise ProviderRefusalError("The model declined the request.", provider=self.name)
        if not content:
            raise ProviderInvalidResponseError(
                f"OpenAI response contained no content (finish_reason: {finish}).", provider=self.name
            )
        yield StreamEvent(type="done", response=GenerateResponse(
            provider=self.name,
            model=model if isinstance(model, str) and model else request.model,
            content=content,
            usage=Usage(
                input_tokens=token_count(usage.get("prompt_tokens")),
                output_tokens=token_count(usage.get("completion_tokens")),
            ),
            finish_reason=_FINISH.get(finish, finish),
            metadata={"finish_reason": finish} if finish else {},
        ))

    def _parse(self, body: dict[str, Any], request: GenerateRequest) -> GenerateResponse:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderInvalidResponseError("OpenAI response has no choices.", provider=self.name)
        choice = choices[0]
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        if message.get("refusal"):
            raise ProviderRefusalError("The model declined the request.", provider=self.name)
        finish = choice.get("finish_reason")
        content = message.get("content") if isinstance(message.get("content"), str) else ""
        tool_calls = self._tool_calls(message.get("tool_calls"), finish, request)
        if not content and not tool_calls:
            raise ProviderInvalidResponseError(
                f"OpenAI response contained no content (finish_reason: {finish}).", provider=self.name
            )
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        model = body.get("model")
        return GenerateResponse(
            provider=self.name,
            model=model if isinstance(model, str) and model else request.model,
            content=content,
            tool_calls=tool_calls,
            usage=Usage(
                input_tokens=token_count(usage.get("prompt_tokens")),
                output_tokens=token_count(usage.get("completion_tokens")),
            ),
            finish_reason=_FINISH.get(finish, finish),
            metadata={k: v for k, v in {"id": body.get("id"), "finish_reason": finish}.items() if v is not None},
        )

    def _tool_calls(self, raw: object, finish: object, request: GenerateRequest) -> list[ToolCall]:
        if not raw:
            return []
        if not request.tools:
            raise ProviderInvalidResponseError("OpenAI returned a tool call although no tools were offered.", provider=self.name)
        if finish == "length":
            raise ProviderInvalidResponseError(
                "The tool call was cut off by the token limit; it was not executed.", provider=self.name
            )
        if not isinstance(raw, list):
            raise ProviderInvalidResponseError("OpenAI returned malformed tool calls.", provider=self.name)
        calls = []
        for item in raw:
            function = item.get("function") if isinstance(item, dict) else None
            call_id = item.get("id") if isinstance(item, dict) else None
            if not (isinstance(call_id, str) and call_id and isinstance(function, dict) and isinstance(function.get("name"), str)):
                raise ProviderInvalidResponseError("OpenAI returned a malformed tool call.", provider=self.name)
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except (TypeError, ValueError):
                raise ProviderInvalidResponseError(
                    f"OpenAI tool call '{call_id}' has arguments that are not valid JSON.", provider=self.name
                ) from None
            if not isinstance(arguments, dict):
                raise ProviderInvalidResponseError(
                    f"OpenAI tool call '{call_id}' has non-object arguments.", provider=self.name
                )
            calls.append(ToolCall(id=call_id, name=function["name"], arguments=arguments))
        return calls


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default
