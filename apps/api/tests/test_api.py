import pytest
from fastapi.testclient import TestClient

from core.model_gateway import ModelGateway
from main import app
from routers.models import get_model_gateway

URL = "/api/v1/models/generate"


@pytest.fixture
def client(registry):
    # Swap in a test registry (mock + exploding) through dependency injection.
    app.dependency_overrides[get_model_gateway] = lambda: ModelGateway(registry)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def body(**overrides):
    data = {
        "provider": "mock",
        "model": "mock-1",
        "messages": [{"role": "user", "content": "ping"}],
    }
    data.update(overrides)
    return data


def test_health_endpoint_unchanged(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "ai-operations-center",
        "version": "1.0.0",
    }


def test_generate_success(client):
    response = client.post(URL, json=body(temperature=0.1, max_tokens=50))

    assert response.status_code == 200
    data = response.json()
    assert data["provider"] == "mock"
    assert data["model"] == "mock-1"
    assert data["content"] == "Mock response to: ping"
    assert data["usage"] == {"input_tokens": 1, "output_tokens": 4}
    assert data["finish_reason"] == "stop"
    assert "latency_ms" in data["metadata"]


@pytest.mark.parametrize(
    "bad",
    [
        {"messages": []},
        {"messages": [{"role": "robot", "content": "hi"}]},
        {"messages": [{"role": "user", "content": ""}]},
        {"temperature": 3},
        {"max_tokens": 0},
        {"model": ""},
        {"unexpected": "field"},
    ],
)
def test_generate_validation_errors(client, bad):
    response = client.post(URL, json=body(**bad))

    assert response.status_code == 422


def test_generate_missing_required_field(client):
    data = body()
    del data["provider"]

    assert client.post(URL, json=data).status_code == 422


def test_generate_unknown_provider(client):
    response = client.post(URL, json=body(provider="nope"))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "provider_not_found"
    assert response.json()["error"]["provider"] == "nope"


def test_generate_provider_failure_is_502(client):
    response = client.post(URL, json=body(provider="exploding"))

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "provider_error"
    # Raw exception text from the provider is not leaked to clients.
    assert "connection reset" not in error["message"]


def test_default_app_wiring(monkeypatch):
    """Without overrides the real app registry is used; unavailable/unconfigured providers map to 503."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(app.state.model_gateway.registry.get("ollama"), "base_url", "http://127.0.0.1:9")
    with TestClient(app) as client:
        assert client.post(URL, json=body()).status_code == 200
        assert client.post(URL, json=body(provider="ollama")).status_code == 503
        assert client.post(URL, json=body(provider="openai")).status_code == 503
