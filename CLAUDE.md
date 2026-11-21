# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

AI Operations Center: an autonomous AI agent orchestration platform, at an early stage. The API exposes `GET /health`, `POST /api/v1/models/generate` (the Model Gateway) and `POST /api/v1/orchestrator/plan` (the Orchestrator, which plans but does not execute). `core/agents`, `core/memory` and `core/tools` are empty placeholders. The web app is the unmodified Vite + React template. `infrastructure/`, `storage/` and `workspace/` are empty directories. `README.md` documents the gateway: architecture, providers, API contract and status codes.

## Layout

- `apps/api/`: FastAPI backend (Python 3.12). Entry point `main.py` (`app`), deps in `requirements.txt` (fastapi, uvicorn, pydantic-settings).
- `apps/web/`: React 19 + TypeScript + Vite frontend, managed with **pnpm**.
- `core/`: shared Python packages used by the API. `model_gateway/` is the provider-agnostic LLM layer. A request flows router (`apps/api/routers/models.py`) → `ModelGateway` (`gateway.py`) → `ProviderRegistry` (`registry.py`) → a `ModelProvider` subclass in `providers/`.
  - Providers only import from the gateway core, never from each other or from the API.
  - The gateway turns any non-`ModelGatewayError` exception from a provider into `ProviderError`.
  - The router maps each `ModelGatewayError` subclass to an HTTP status through the `ERROR_STATUS` dict. Add new error types there.
  - The app builds the gateway once as `app.state.model_gateway` in `main.py`. Endpoints receive it through the `get_model_gateway` dependency, and tests override that dependency.
  - `mock` and `anthropic` are working providers. `openai` and `ollama` build payloads (`build_payload`) but raise `ProviderNotImplementedError`.
  - `anthropic` makes raw `httpx` calls to `/v1/messages` with `anthropic-version: 2026-10-21`. It never sends `temperature`, because that API version rejects it on every model.
  - Its tests inject `httpx.MockTransport` through the `transport=` constructor argument. No test may hit the real API, even when a key is set.
  - Upstream failures map to the `Provider*Error` subclasses in `base.py`, and their HTTP statuses live in `ERROR_STATUS` in `routers/models.py`. A subclass without an entry inherits its parent's status (the handler walks the MRO).
  - Anthropic config comes from env vars. `docker-compose.yml` passes them through from `./.env`, which git ignores; `.env.example` is the template. Env changes need `docker compose up -d api`, because `restart` does not reload them.
  - `GenerateRequest.response_format="json"` requests structured output. In JSON mode the mock returns the last ` ```json ` block in the system messages, which is how the orchestrator's example plan becomes the mock's answer.
- `core/orchestrator/` takes an objective and produces a validated `ExecutionPlan`.
  - `planner.py`: prompt, call through `ModelGateway`, JSON extraction.
  - `schemas.py`: the plan models. `order_tasks` validates the dependency graph and sorts tasks topologically.
  - `errors.py`: orchestrator errors.
  - The orchestrator talks to models only through the gateway. Gateway errors propagate unchanged, and the orchestrator's own errors map to 502 in `apps/api/routers/orchestrator.py`.
  - `get_orchestrator` depends on `get_model_gateway`, so overriding the gateway in tests also covers the orchestrator.
  - Self-repair: `Orchestrator.create_plan` makes at most one repair call, and only when `_parse_plan` raises an `OrchestratorError`. `ModelGatewayError`s are never caught there.
  - The repair reuses `SYSTEM_PROMPT`, and its user message comes from `build_repair_prompt`, which puts the untrusted previous output and the errors inside escaped `<previous_output>` / `<validation_errors>` blocks.
  - Tests use the `scripted` provider from `tests/conftest.py`. Set `content` for a fixed reply, or queue per-call replies (strings, or exceptions to raise) in `responses`. `requests` records every call.
- `workspace/`, `storage/`: runtime data directories mounted into the API container.

## Running

The primary dev workflow is Docker Compose, which runs both services with hot reload:

```sh
docker compose up            # api on :8000, web on :5173
docker compose logs -f api
```

The compose volume mounts matter for imports. Inside the `api` container, `apps/api` is `/app` and `core/` is mounted at `/app/core`, so API code imports shared code as `from core.model_gateway import ...`. `workspace/` and `storage/` are mounted at `/app/workspace` and `/app/storage`. When running the API outside Docker, put both `apps/api` and the repo root on `PYTHONPATH` so that `core` resolves the same way:

```sh
cd apps/api
pip install -r requirements.txt
PYTHONPATH=.:../.. uvicorn main:app --reload --port 8000
```

Tests (pytest with `asyncio_mode = auto`, config in `apps/api/pytest.ini`). Test deps are in `requirements-dev.txt`, which the container doesn't install on startup:

```sh
docker compose exec api pip install -r requirements-dev.txt        # once per container
docker compose exec api python -m pytest
docker compose exec api python -m pytest tests/test_gateway.py::test_gateway_unknown_provider
```

Frontend (run from `apps/web`):

```sh
pnpm install
pnpm dev        # Vite dev server
pnpm build      # tsc -b && vite build (type-check + bundle)
pnpm lint       # eslint
```

In Docker, `node_modules` and the pnpm store live in named volumes (`web_node_modules`, `pnpm_store`), so packages installed on the host don't reach the container. Recreate the volume after dependency changes if the container gets out of sync.

## Notes

- `apps/web/.pnpm-store/` is a local pnpm content store that ended up inside the app directory. The root `.gitignore` excludes it.
- The git default branch is `main`, but the working branch is currently `master` with no commits.
