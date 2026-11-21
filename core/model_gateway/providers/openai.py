"""OpenAI provider (scaffold: builds the payload, makes no API calls yet)."""

import os
from typing import Any

from ..base import ModelProvider, ProviderNotConfiguredError, ProviderNotImplementedError
from ..schemas import GenerateRequest, GenerateResponse, ResponseFormat


class OpenAIProvider(ModelProvider):
    name = "openai"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY")

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    @staticmethod
    def build_payload(request: GenerateRequest) -> dict[str, Any]:
        """Map the gateway contract to the Chat Completions body."""
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [{"role": m.role.value, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
            "max_completion_tokens": request.max_tokens,
        }
        if request.response_format == ResponseFormat.JSON:
            payload["response_format"] = {"type": "json_object"}
        return payload

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        if not self.is_configured:
            raise ProviderNotConfiguredError("OPENAI_API_KEY is not set.", provider=self.name)
        self.build_payload(request)
        # Next step: POST to /v1/chat/completions and map choices[0].message.content,
        # usage.prompt_tokens/completion_tokens and finish_reason.
        raise ProviderNotImplementedError(
            "OpenAI provider is not implemented yet.", provider=self.name
        )
