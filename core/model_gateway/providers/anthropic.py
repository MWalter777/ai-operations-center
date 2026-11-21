"""Anthropic Claude provider (scaffold: builds the payload, makes no API calls yet)."""

import os
from typing import Any

from ..base import ModelProvider, ProviderNotConfiguredError, ProviderNotImplementedError
from ..schemas import GenerateRequest, GenerateResponse, Role


class AnthropicProvider(ModelProvider):
    name = "anthropic"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("ANTHROPIC_API_KEY")

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    @staticmethod
    def build_payload(request: GenerateRequest) -> dict[str, Any]:
        """Map the gateway contract to the Messages API body.

        Claude takes system prompts as a top-level ``system`` field, not as a message.
        ``response_format=json`` has no request flag here; JSON output is driven by
        the prompt (callers already parse and validate the result).
        """
        system = "\n\n".join(m.content for m in request.messages if m.role == Role.SYSTEM)
        payload: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
            "messages": [
                {"role": m.role.value, "content": m.content}
                for m in request.messages
                if m.role != Role.SYSTEM
            ],
        }
        if system:
            payload["system"] = system
        return payload

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        if not self.is_configured:
            raise ProviderNotConfiguredError(
                "ANTHROPIC_API_KEY is not set.", provider=self.name
            )
        self.build_payload(request)
        # Next step: POST the payload to /v1/messages and map content[].text,
        # usage.input_tokens/output_tokens and stop_reason into GenerateResponse.
        raise ProviderNotImplementedError(
            "Anthropic provider is not implemented yet.", provider=self.name
        )
