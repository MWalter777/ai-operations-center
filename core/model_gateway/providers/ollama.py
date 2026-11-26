"""Ollama provider for local models: raw HTTP calls to ``/api/chat`` via httpx.

Supports text, JSON mode (``format: json``) and tool calling for models whose
``/api/show`` capabilities include ``tools`` (e.g. llama3.2, llama3.1, qwen2.5).
``model_supports_tools`` says which; callers offer tools only to those models.
Ollama may not issue call ids, so missing ones are generated, and tool results
go back as ``tool`` messages named after the call they answer.
"""

import json
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..base import ModelProvider, ProviderBadRequestError, ProviderError, ProviderInvalidResponseError
from ..schemas import (
    GenerateRequest,
    GenerateResponse,
    Message,
    ResponseFormat,
    Role,
    StreamEvent,
    ToolCall,
    Usage,
)
from ._http import error_detail, http_error, json_body, open_stream, parse_json_line, post_json, token_count

DEFAULT_BASE_URL = "http://localhost:11434"
DEFAULT_TIMEOUT_SECONDS = 300.0
# Context window requested per call (tokens), capped at each model's trained maximum.
# Ollama's own default (4096) silently drops the start of longer prompts.
DEFAULT_NUM_CTX = 16_384


class OllamaProvider(ModelProvider):
    """Ollama needs no API key, only a reachable server URL (``OLLAMA_BASE_URL``)."""

    name = "ollama"
    label = "Ollama (local)"
    kind = "local"
    required_env = ("OLLAMA_BASE_URL",)
    notes = (
        "Local models served by Ollama. Pull a model first (ollama pull <model>). Tool calling (agents that "
        "write files) works with models that support it, such as llama3.2 or dolphin3-abliterated."
    )
    supports_tools = True  # per model: see model_supports_tools

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        num_ctx: int | None = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout if timeout is not None else DEFAULT_TIMEOUT_SECONDS
        self._transport = transport
        self.num_ctx = num_ctx if num_ctx is not None else _env_int("OLLAMA_NUM_CTX", DEFAULT_NUM_CTX)
        # /api/show per model: (trained context length or None, capabilities or None)
        self._show: dict[str, tuple[int | None, frozenset[str] | None]] = {}

    @staticmethod
    def build_payload(request: GenerateRequest) -> dict[str, Any]:
        """Map the gateway contract to the /api/chat body."""
        names: dict[str, str] = {}  # tool call id -> tool name, for the tool messages
        messages: list[dict[str, Any]] = []
        for m in request.messages:
            messages.extend(_ollama_messages(m, names))
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_tokens,
            },
        }
        if request.tools:
            payload["tools"] = [
                {"type": "function",
                 "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
                for t in request.tools
            ]
        elif request.response_format == ResponseFormat.JSON:
            # Not with tools: constraining the output to JSON stops the model from emitting tool calls.
            payload["format"] = "json"
        return payload

    async def context_window(self, model: str) -> int:
        """Tokens the model reads per call: ``num_ctx`` capped at the model's trained
        context length (looked up once per model; ``num_ctx`` if unknown)."""
        trained, _ = await self._model_info(model)
        return min(self.num_ctx, trained) if trained else self.num_ctx

    async def model_supports_tools(self, model: str) -> bool:
        """Whether Ollama reports the ``tools`` capability for this model. Unknown
        (old server, model not pulled, unreachable) counts as no."""
        _, capabilities = await self._model_info(model)
        return capabilities is not None and "tools" in capabilities

    async def _model_info(self, model: str) -> tuple[int | None, frozenset[str] | None]:
        if model in self._show:
            return self._show[model]
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=5.0, transport=self._transport) as client:
                response = await client.post("/api/show", json={"model": model})
            body = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            body = None
        if not isinstance(body, dict):
            return None, None  # not cached: retry the lookup next time
        info = body.get("model_info")
        lengths = [
            v for k, v in (info.items() if isinstance(info, dict) else ())
            if k.endswith(".context_length") and isinstance(v, int) and v > 0
        ]
        caps = body.get("capabilities")
        capabilities = frozenset(c for c in caps if isinstance(c, str)) if isinstance(caps, list) else None
        self._show[model] = (lengths[0] if lengths else None, capabilities)
        return self._show[model]

    async def _payload(self, request: GenerateRequest, *, stream: bool) -> dict[str, Any]:
        payload = self.build_payload(request)
        payload["stream"] = stream
        payload["options"]["num_ctx"] = await self.context_window(request.model)
        return payload

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        response = await post_json(
            provider=self.name,
            label=f"Ollama at {self.base_url}",
            base_url=self.base_url,
            path="/api/chat",
            payload=await self._payload(request, stream=False),
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
            connect_timeout=3.0,
            transport=self._transport,
            unreachable_hint="Is Ollama running and OLLAMA_BASE_URL correct?",
        )
        if response.status_code >= 400:
            raise self._error(response, request)

        body = json_body(self.name, "Ollama", response)
        message = body.get("message") if isinstance(body.get("message"), dict) else {}
        content = message.get("content")
        content = content if isinstance(content, str) else ""
        tool_calls = self._tool_calls(message.get("tool_calls"), request)
        if not content and not tool_calls:
            raise ProviderInvalidResponseError("Ollama response contained no content.", provider=self.name)
        done_reason = body.get("done_reason")
        return GenerateResponse(
            provider=self.name,
            model=body.get("model") if isinstance(body.get("model"), str) else request.model,
            content=content,
            tool_calls=tool_calls,
            usage=Usage(
                input_tokens=token_count(body.get("prompt_eval_count")),
                output_tokens=token_count(body.get("eval_count")),
            ),
            finish_reason="tool_calls" if tool_calls else {"stop": "stop", "length": "length"}.get(done_reason, done_reason),
            metadata={"done_reason": done_reason} if done_reason else {},
        )

    def _tool_calls(self, raw: object, request: GenerateRequest) -> list[ToolCall]:
        if not raw:
            return []
        if not request.tools:
            raise ProviderInvalidResponseError("Ollama returned a tool call although no tools were offered.",
                                               provider=self.name)
        if not isinstance(raw, list):
            raise ProviderInvalidResponseError("Ollama returned malformed tool calls.", provider=self.name)
        calls = []
        for n, item in enumerate(raw):
            function = item.get("function") if isinstance(item, dict) else None
            if not (isinstance(function, dict) and isinstance(function.get("name"), str) and function["name"]):
                raise ProviderInvalidResponseError("Ollama returned a malformed tool call.", provider=self.name)
            arguments = function.get("arguments") or {}
            if isinstance(arguments, str):  # some models/templates return a JSON string
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    raise ProviderInvalidResponseError(
                        f"Ollama tool call '{function['name']}' has arguments that are not valid JSON.",
                        provider=self.name,
                    ) from None
            if not isinstance(arguments, dict):
                raise ProviderInvalidResponseError(
                    f"Ollama tool call '{function['name']}' has non-object arguments.", provider=self.name
                )
            call_id = item.get("id") if isinstance(item.get("id"), str) and item.get("id") else f"call_{n}"
            calls.append(ToolCall(id=call_id, name=function["name"], arguments=arguments))
        return calls

    def _error(self, response: httpx.Response, request: GenerateRequest) -> Exception:
        if response.status_code == 404:
            detail = error_detail(response)
            return ProviderBadRequestError(
                f"Ollama: {detail or 'model not found'}. Pull it first: ollama pull {request.model}",
                provider=self.name,
            )
        return http_error(self.name, "Ollama", response)

    supports_streaming = True

    async def stream(self, request: GenerateRequest) -> AsyncIterator[StreamEvent]:
        """/api/chat with ``stream: true``: one JSON object per line; the last has ``done``."""
        parts: list[str] = []
        async with open_stream(
            provider=self.name,
            label=f"Ollama at {self.base_url}",
            base_url=self.base_url,
            path="/api/chat",
            payload=await self._payload(request, stream=True),
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
            connect_timeout=3.0,
            transport=self._transport,
            on_error=lambda r: self._error(r, request),
            unreachable_hint="Is Ollama running and OLLAMA_BASE_URL correct?",
        ) as response:
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                chunk = parse_json_line(self.name, "Ollama", line)
                if chunk.get("error"):
                    raise ProviderError(f"Ollama error: {str(chunk['error'])[:300]}", provider=self.name)
                message = chunk.get("message") if isinstance(chunk.get("message"), dict) else {}
                text = message.get("content")
                if isinstance(text, str) and text:
                    parts.append(text)
                    yield StreamEvent(type="delta", text=text)
                if chunk.get("done"):
                    content = "".join(parts)
                    if not content:
                        raise ProviderInvalidResponseError("Ollama response contained no content.", provider=self.name)
                    done_reason = chunk.get("done_reason")
                    yield StreamEvent(type="done", response=GenerateResponse(
                        provider=self.name,
                        model=chunk.get("model") if isinstance(chunk.get("model"), str) else request.model,
                        content=content,
                        usage=Usage(
                            input_tokens=token_count(chunk.get("prompt_eval_count")),
                            output_tokens=token_count(chunk.get("eval_count")),
                        ),
                        finish_reason={"stop": "stop", "length": "length"}.get(done_reason, done_reason),
                        metadata={"done_reason": done_reason} if done_reason else {},
                    ))
                    return
        raise ProviderInvalidResponseError("Ollama stream ended before it was done.", provider=self.name)

    async def list_models(self) -> list[str] | None:
        """Installed models, or None when the server is not reachable (short timeout)."""
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=2.0, transport=self._transport) as client:
                response = await client.get("/api/tags")
            models = response.json().get("models", []) if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        if models is None:
            return None
        return sorted(m["name"] for m in models if isinstance(m, dict) and isinstance(m.get("name"), str))


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "") or default)
    except ValueError:
        return default
    return value if value >= 512 else default


def _ollama_messages(message: Message, names: dict[str, str]) -> list[dict[str, Any]]:
    """One gateway message as /api/chat messages (tool results become one ``tool``
    message each, named after the call they answer)."""
    if message.role == Role.TOOL:
        return [
            {"role": "tool", "content": r.content, "tool_name": names.get(r.tool_call_id, "")}
            for r in message.tool_results
        ]
    if message.tool_calls:
        for c in message.tool_calls:
            names[c.id] = c.name
        return [{
            "role": "assistant",
            "content": message.content,
            "tool_calls": [{"function": {"name": c.name, "arguments": c.arguments}} for c in message.tool_calls],
        }]
    return [{"role": message.role.value, "content": message.content}]
