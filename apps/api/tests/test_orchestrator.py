import json

import pytest

from core.model_gateway import ProviderError, ProviderNotFoundError, ResponseFormat
from core.orchestrator import (
    InvalidModelResponseError,
    InvalidPlanError,
    Orchestrator,
    PlanRequest,
    TaskStatus,
    extract_json_object,
)

OBJECTIVE = "Build a scalable REST API for a task management application"


def task(id, deps=(), agent="developer", **extra):
    return {
        "id": id,
        "title": f"Task {id}",
        "description": f"Do {id}",
        "agent_type": agent,
        "dependencies": list(deps),
        **extra,
    }


def plan_json(*tasks, summary="Plan summary"):
    return json.dumps({"objective": "ignored", "summary": summary, "tasks": list(tasks)})


@pytest.fixture
def orchestrator(gateway):
    return Orchestrator(gateway)


def request(provider="scripted"):
    return PlanRequest(objective=OBJECTIVE, provider=provider, model="m-1")


async def test_mock_provider_produces_valid_plan(orchestrator):
    result = await orchestrator.create_plan(request(provider="mock"))

    plan = result.plan
    assert plan.objective == OBJECTIVE
    assert plan.summary
    assert [t.id for t in plan.tasks] == ["t1", "t2", "t3", "t4", "t5"]
    assert {t.agent_type.value for t in plan.tasks} == {
        "researcher", "analyst", "developer", "qa", "reviewer"
    }
    assert all(t.status == TaskStatus.PENDING for t in plan.tasks)
    assert plan.tasks[-1].dependencies == ["t3", "t4"]
    assert result.provider == "mock"
    assert result.model == "m-1"
    assert result.usage.output_tokens > 0


async def test_requests_json_through_the_gateway(orchestrator, scripted):
    scripted.content = plan_json(task("a"))
    await orchestrator.create_plan(request())

    sent = scripted.last_request
    assert sent.response_format == ResponseFormat.JSON
    assert sent.messages[0].role == "system"
    assert OBJECTIVE in sent.messages[-1].content


async def test_multiple_dependencies_are_reordered_stably(orchestrator, scripted):
    # Model lists the dependent task first; the plan comes back topologically ordered.
    scripted.content = plan_json(
        task("deploy", ["build", "test"]),
        task("research", agent="researcher"),
        task("build", ["research"]),
        task("test", ["build"], agent="qa"),
        task("docs", ["research"]),
    )
    plan = (await orchestrator.create_plan(request())).plan

    assert [t.id for t in plan.tasks] == ["research", "build", "docs", "test", "deploy"]


async def test_parses_json_wrapped_in_prose_and_fences(orchestrator, scripted):
    scripted.content = f"Here is the plan:\n```json\n{plan_json(task('a'))}\n```\nGood luck!"
    plan = (await orchestrator.create_plan(request())).plan

    assert [t.id for t in plan.tasks] == ["a"]


async def test_model_supplied_status_is_ignored_and_agent_type_normalized(orchestrator, scripted):
    scripted.content = plan_json(task("a", agent=" QA ", status="completed"))
    plan = (await orchestrator.create_plan(request())).plan

    assert plan.tasks[0].status == TaskStatus.PENDING
    assert plan.tasks[0].agent_type == "qa"


async def test_non_json_response_rejected(orchestrator, scripted):
    scripted.content = "Sure! First research, then build."

    with pytest.raises(InvalidModelResponseError) as exc_info:
        await orchestrator.create_plan(request())
    assert exc_info.value.provider == "scripted"


@pytest.mark.parametrize(
    ("content", "expected_detail"),
    [
        (json.dumps({"summary": "s"}), "tasks"),
        (plan_json(), "at least 1"),
        (plan_json(task("a"), task("a")), "Duplicate task ids: a"),
        (plan_json(task("a", ["ghost"])), "unknown task(s): ghost"),
        (plan_json(task("a", ["a"])), "'a' depends on itself"),
        (plan_json(task("a", ["c"]), task("b", ["a"]), task("c", ["b"]), task("d")),
         "Circular dependency among tasks: a, b, c"),
        (plan_json(task("a", agent="manager")), "agent_type"),
        (plan_json(task("a"), summary=""), "summary"),
        (plan_json(task("bad id!")), "tasks.0.id"),
    ],
    ids=["no-tasks", "empty-tasks", "duplicate-ids", "missing-dependency", "self-dependency",
         "cycle", "unknown-agent", "empty-summary", "bad-id"],
)
async def test_invalid_plans_rejected(orchestrator, scripted, content, expected_detail):
    scripted.content = content

    with pytest.raises(InvalidPlanError) as exc_info:
        await orchestrator.create_plan(request())
    assert any(expected_detail in d for d in exc_info.value.details), exc_info.value.details


async def test_unknown_provider_propagates_gateway_error(orchestrator):
    with pytest.raises(ProviderNotFoundError):
        await orchestrator.create_plan(request(provider="nope"))


async def test_provider_failure_propagates_gateway_error(orchestrator):
    with pytest.raises(ProviderError):
        await orchestrator.create_plan(request(provider="exploding"))


@pytest.mark.parametrize("objective", ["", "   "])
def test_empty_objective_rejected(objective):
    with pytest.raises(ValueError):
        PlanRequest(objective=objective, provider="mock", model="m")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"a": 1}', {"a": 1}),
        ('```\n{"a": 1}\n```', {"a": 1}),
        ('noise {"a": {"b": 2}} noise', {"a": {"b": 2}}),
        ("[1, 2]", None),
        ("not json", None),
        ('{"a": 1', None),
    ],
)
def test_extract_json_object(text, expected):
    assert extract_json_object(text) == expected
