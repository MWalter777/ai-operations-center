"""Ollama provider for local models: raw HTTP calls to ``/api/chat`` via httpx.

Supports text and JSON mode (``format: json``). Tool calling is **not**
enabled: Ollama's support depends on the model and it issues no call ids, so
the gateway rejects tool requests for this provider rather than guessing.
"""

import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..base import ModelProvider, ProviderBadRequestError, ProviderError, ProviderInvalidResponseError
from ..schemas import GenerateRequest, GenerateResponse, ResponseFormat, StreamEvent, Usage
from ._http import error_detail, http_error, json_body, open_stream, parse_json_line, post_json, token_count

DEFAULT_BASE_URL = "http://localhost:11434"
DEFAULT_TIMEOUT_SECONDS = 300.0


class OllamaProvider(ModelProvider):
    """Ollama needs no API key, only a reachable server URL (``OLLAMA_BASE_URL``)."""

    name = "ollama"
    label = "Ollama (local)"
    kind = "local"
    required_env = ("OLLAMA_BASE_URL",)
    notes = "Local models served by Ollama. Pull a model first (ollama pull <model>). No tool calling."

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout if timeout is not None else DEFAULT_TIMEOUT_SECONDS
        self._transport = transport

    @staticmethod
    def build_payload(request: GenerateRequest) -> dict[str, Any]:
        """Map the gateway contract to the /api/chat body."""
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [{"role": m.role.value, "content": m.content} for m in request.messages],
            "stream": False,
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_tokens,
            },
        }
        if request.response_format == ResponseFormat.JSON:
            payload["format"] = "json"
        return payload

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        response = await post_json(
            provider=self.name,
            label=f"Ollama at {self.base_url}",
            base_url=self.base_url,
            path="/api/chat",
            payload=self.build_payload(request),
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
        if not isinstance(content, str) or not content:
            raise ProviderInvalidResponseError("Ollama response contained no content.", provider=self.name)
        done_reason = body.get("done_reason")
        return GenerateResponse(
            provider=self.name,
            model=body.get("model") if isinstance(body.get("model"), str) else request.model,
            content=content,
            usage=Usage(
                input_tokens=token_count(body.get("prompt_eval_count")),
                output_tokens=token_count(body.get("eval_count")),
            ),
            finish_reason={"stop": "stop", "length": "length"}.get(done_reason, done_reason),
            metadata={"done_reason": done_reason} if done_reason else {},
        )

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
            payload={**self.build_payload(request), "stream": True},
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
