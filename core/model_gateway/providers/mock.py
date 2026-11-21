"""Deterministic offline provider for tests and local development."""

import json
import re

from ..base import ModelProvider
from ..schemas import GenerateRequest, GenerateResponse, ResponseFormat, Role, Usage

_JSON_BLOCK = re.compile(r"```json\s*(.*?)```", re.DOTALL)


def _count_tokens(text: str) -> int:
    # Whitespace split is a rough stand-in for a tokenizer; good enough for a mock.
    return len(text.split())


class MockProvider(ModelProvider):
    """No network, no credentials, no cost.

    - Text mode: echoes the last user message back.
    - JSON mode: returns the last ```json fenced block found in the system
      messages (i.e. the example output a prompt shows the model), or a JSON
      object wrapping the echo when there is none.
    """

    name = "mock"

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        last_user = next(
            (m.content for m in reversed(request.messages) if m.role == Role.USER), ""
        )
        echo = f"Mock response to: {last_user}"

        if request.response_format == ResponseFormat.JSON:
            content = self._json_example(request) or json.dumps({"response": echo})
            truncated = False
        else:
            words = echo.split()
            truncated = len(words) > request.max_tokens
            content = " ".join(words[: request.max_tokens])

        return GenerateResponse(
            provider=self.name,
            model=request.model,
            content=content,
            usage=Usage(
                input_tokens=sum(_count_tokens(m.content) for m in request.messages),
                output_tokens=_count_tokens(content),
            ),
            finish_reason="length" if truncated else "stop",
            metadata={"mock": True, "temperature": request.temperature},
        )

    @staticmethod
    def _json_example(request: GenerateRequest) -> str | None:
        system_text = "\n".join(m.content for m in request.messages if m.role == Role.SYSTEM)
        blocks = _JSON_BLOCK.findall(system_text)
        return blocks[-1].strip() if blocks else None
