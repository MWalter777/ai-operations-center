"""Ollama provider for local models (scaffold: builds the payload, makes no calls yet)."""

import os
from typing import Any

from ..base import ModelProvider, ProviderNotImplementedError
from ..schemas import GenerateRequest, GenerateResponse, ResponseFormat

DEFAULT_BASE_URL = "http://localhost:11434"


class OllamaProvider(ModelProvider):
    """Ollama needs no API key, only a reachable server URL."""

    name = "ollama"

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")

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
        self.build_payload(request)
        # Next step: POST to f"{self.base_url}/api/chat" and map message.content,
        # prompt_eval_count/eval_count and done_reason.
        raise ProviderNotImplementedError(
            "Ollama provider is not implemented yet.", provider=self.name
        )
