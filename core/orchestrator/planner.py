"""Turns an objective into a validated ExecutionPlan via the Model Gateway."""

import json
import re
from typing import Any

from pydantic import ValidationError

from core.model_gateway import GenerateRequest, Message, ModelGateway, ResponseFormat, Role

from .errors import InvalidModelResponseError, InvalidPlanError
from .schemas import AgentType, ExecutionPlan, PlanRequest, PlanResponse

_EXAMPLE_PLAN = {
    "objective": "Example objective",
    "summary": "Clarify requirements, design and build the solution, then test and review it.",
    "tasks": [
        {
            "id": "t1",
            "title": "Gather requirements",
            "description": "Research the domain and list functional and non-functional requirements.",
            "agent_type": "researcher",
            "dependencies": [],
        },
        {
            "id": "t2",
            "title": "Design the solution",
            "description": "Turn the requirements into an architecture and a task breakdown.",
            "agent_type": "analyst",
            "dependencies": ["t1"],
        },
        {
            "id": "t3",
            "title": "Implement the solution",
            "description": "Build the components described in the design.",
            "agent_type": "developer",
            "dependencies": ["t2"],
        },
        {
            "id": "t4",
            "title": "Test the implementation",
            "description": "Write and run tests against the requirements.",
            "agent_type": "qa",
            "dependencies": ["t3"],
        },
        {
            "id": "t5",
            "title": "Final review",
            "description": "Review the implementation and test results against the objective.",
            "agent_type": "reviewer",
            "dependencies": ["t3", "t4"],
        },
    ],
}

SYSTEM_PROMPT = f"""\
You are the planning component of a multi-agent operations platform.
Break the user's objective into concrete tasks that specialist agents can execute.

Respond with a single JSON object and nothing else, using this shape:
{{"objective": string, "summary": string, "tasks": [{{"id": string, "title": string,
"description": string, "agent_type": string, "dependencies": [task ids]}}]}}

Rules:
- agent_type must be one of: {", ".join(a.value for a in AgentType)}.
- Task ids are short unique slugs (letters, digits, "-", "_", ".").
- dependencies may only reference ids of other tasks in this plan.
- A task must never depend on itself, and there must be no circular dependencies.
- List tasks so that each task appears after the tasks it depends on.
- summary is one or two sentences describing the overall approach.

Example output:
```json
{json.dumps(_EXAMPLE_PLAN, indent=2)}
```"""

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


def _format_validation_error(exc: ValidationError) -> list[str]:
    details = []
    for err in exc.errors():
        location = ".".join(str(part) for part in err["loc"])
        message = err["msg"].removeprefix("Value error, ")
        details.append(f"{location}: {message}" if location else message)
    return details


class Orchestrator:
    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    async def create_plan(self, request: PlanRequest) -> PlanResponse:
        response = await self.gateway.generate(
            GenerateRequest(
                provider=request.provider,
                model=request.model,
                messages=[
                    Message(role=Role.SYSTEM, content=SYSTEM_PROMPT),
                    Message(role=Role.USER, content=f"Objective: {request.objective}"),
                ],
                temperature=request.temperature,
                max_tokens=request.max_tokens,
                response_format=ResponseFormat.JSON,
            )
        )

        data = extract_json_object(response.content)
        if data is None:
            raise InvalidModelResponseError(
                "The model response did not contain a JSON object.",
                provider=request.provider,
            )

        # The request is the source of truth for the objective, and status is
        # owned by the orchestrator (every new task starts as pending).
        data["objective"] = request.objective
        for task in data.get("tasks") or []:
            if isinstance(task, dict):
                task.pop("status", None)

        try:
            plan = ExecutionPlan.model_validate(data)
        except ValidationError as exc:
            raise InvalidPlanError(
                "The model returned an invalid execution plan.",
                provider=request.provider,
                details=_format_validation_error(exc),
            ) from exc

        return PlanResponse(
            plan=plan, provider=response.provider, model=response.model, usage=response.usage
        )
