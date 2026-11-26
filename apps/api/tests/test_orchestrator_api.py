import pytest
from fastapi.testclient import TestClient

from core.model_gateway import ModelGateway
from main import app
from routers.models import get_model_gateway

URL = "/api/v1/orchestrator/plan"


@pytest.fixture
def client(registry):
    app.dependency_overrides[get_model_gateway] = lambda: ModelGateway(registry)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def body(**overrides):
    data = {
        "objective": "Build a scalable REST API for a task management application",
        "provider": "mock",
        "model": "mock-model",
    }
    data.update(overrides)
    return data


def test_plan_success_with_mock(client):
    response = client.post(URL, json=body())

    assert response.status_code == 200
    data = response.json()
    assert data["provider"] == "mock"
    assert data["model"] == "mock-model"
    assert data["plan"]["objective"] == body()["objective"]
    tasks = data["plan"]["tasks"]
    assert len(tasks) == 5
    assert set(tasks[0]) == {"id", "title", "description", "agent_type", "dependencies", "status"}
    assert all(t["status"] == "pending" for t in tasks)


@pytest.mark.parametrize(
    "bad",
    [{"objective": ""}, {"objective": "   "}, {"model": ""}, {"temperature": 5}, {"extra": 1}],
)
def test_plan_request_validation(client, bad):
    assert client.post(URL, json=body(**bad)).status_code == 422


def test_plan_missing_provider(client):
    data = body()
    del data["provider"]

    assert client.post(URL, json=data).status_code == 422


def test_plan_unknown_provider(client):
    response = client.post(URL, json=body(provider="nope"))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "provider_not_found"


def test_plan_provider_failure(client):
    response = client.post(URL, json=body(provider="exploding"))

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "provider_error"


def test_plan_invalid_model_response(client, scripted):
    scripted.content = "I cannot produce JSON today."
    response = client.post(URL, json=body(provider="scripted"))

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "invalid_model_response"
    assert error["provider"] == "scripted"


def test_plan_invalid_plan_includes_details(client, scripted):
    scripted.content = (
        '{"summary": "s", "tasks": ['
        '{"id": "a", "title": "A", "description": "a", "agent_type": "qa", "dependencies": ["b"]},'
        '{"id": "b", "title": "B", "description": "b", "agent_type": "qa", "dependencies": ["a"]}]}'
    )
    response = client.post(URL, json=body(provider="scripted"))

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "invalid_plan"
    assert error["details"] == ["Circular dependency among tasks: a, b"]


def test_default_app_wiring_uses_real_mock(monkeypatch):
    monkeypatch.setattr(app.state.model_gateway.registry.get("ollama"), "base_url", "http://127.0.0.1:9")
    with TestClient(app) as client:
        assert client.post(URL, json=body()).status_code == 200
        assert client.post(URL, json=body(provider="ollama")).status_code == 503
