"""Provider-independent helpers for working with model text.

Shared by every gateway consumer (orchestrator planner, agents) so each one
parses model output and delimits untrusted text the same way.
"""

import json
import re
from typing import Any

_FENCED = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Best-effort extraction of one JSON object from model output.

    Tries the raw text, then fenced code blocks, then the outermost ``{...}`` span.
    """
    candidates = [text.strip(), *_FENCED.findall(text)]
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])

    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def fence(text: str, tag: str) -> str:
    """Wrap untrusted text in <tag> delimiters it cannot close early."""
    safe = text.replace(f"</{tag}", f"<\\/{tag}")
    return f"<{tag}>\n{safe}\n</{tag}>"
