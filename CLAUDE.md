# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

AI Operations Center is a multi-agent orchestration platform:
- FastAPI backend.
- React web app.
- A sandboxed pytest runner.
- An Ollama server (`ollama` service, `ollama/ollama:0.40.18`). Models live in the `ollama_models` volume; GPU via `docker-compose.gpu.yml`, which the local `.env` enables through `COMPOSE_FILE`.

All four run under Docker Compose (`docker compose up --build`). App at http://localhost:5173, API docs at http://localhost:8000/docs.

API surface:
- `/health`
- `/api/v1/models/{generate,providers}`
- `/api/v1/system/settings`
- `/api/v1/orchestrator/` endpoints:
  - `plan` (sync, planning only), `plans` (server-side drafts), `execute` (sync).
  - `executions`: async start, list with filter and pagination, get, cancel.
  - `executions/{id}/files[/content|/download]`.
  - `stats`.
- `/api/v1/projects` (list, get, rename, files, delete) and `/api/v1/chat/conversations` (CRUD + `messages`, delete all).
- `/api/v1/batch/jobs`: long texts processed in parts (create, list, get, result, source, cancel, resume, delete).

`core/memory`, `infrastructure/` are empty placeholders. `README.md` is the full reference: config, API, permissions and the sandbox.

## Layout

- `apps/api/`: FastAPI backend (Python 3.12). Entry point `main.py` (`app`), deps in `requirements.txt` (fastapi, uvicorn, pydantic-settings).
- `apps/web/`: React 19 + TypeScript + Vite frontend, managed with **pnpm**.
- `core/`: shared Python packages used by the API. `model_gateway/` is the provider-agnostic LLM layer. A request flows router (`apps/api/routers/models.py`) → `ModelGateway` (`gateway.py`) → `ProviderRegistry` (`registry.py`) → a `ModelProvider` subclass in `providers/`.
  - Providers only import from the gateway core, never from each other or from the API.
  - The gateway turns any non-`ModelGatewayError` exception from a provider into `ProviderError`.
  - The router maps each `ModelGatewayError` subclass to an HTTP status through the `ERROR_STATUS` dict. Add new error types there.
  - The app builds the gateway once as `app.state.model_gateway` in `main.py`. Endpoints receive it through the `get_model_gateway` dependency, and tests override that dependency.
  - Providers: `mock` (demo, canned answers, no tools), `anthropic` and `openai` (text, JSON, tools), `ollama` (text, JSON, tools per model; `list_models` via `/api/tags`). Shared HTTP error mapping is in `providers/_http.py`. Each provider declares `label`/`kind`/`suggested_models`/`required_env`/`notes` for `GET /models/providers`.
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
  - Execution: `executor.py` holds `ExecutionEngine` (the asyncio scheduler; handles `CancelledError` by marking tasks `cancelled`; `on_change` persists), `build_report`, `mark_interrupted` and `execute_objective`. `execution.py` holds the state models and `ExecutionRegistry` (in-memory cache in front of the SQLite `ExecutionStore` from `store.py`, `storage/aoc.db`).
  - `manager.py`: `ExecutionManager` runs async executions as background tasks (planning if needed, cancel, execution timeout, `shutdown()` marks running ones `interrupted`) and `PlanDraftStore` (server-side approved plans, 1 h, single use). `main.py` marks stale active rows `interrupted` at import.
  - The engine mutates an `Execution` in place, so a GET during a run sees live state.
  - The scheduler starts a task only when all its deps are `completed`, respects `max_concurrency`, and marks transitive dependents `skipped` on failure. `_run_task` never raises: every failure becomes a `TaskError` code.
  - `TaskStatus` has execution states, but the planner still forces every plan task to `pending`.
- Projects: an execution's `project_id` (defaults to its own id) names its workspace, `workspace/<project_id>/`. `project_id` on `ExecutionRequest` / `StartExecutionRequest` continues a project. `routers/orchestrator.py::project_context_for` checks it exists (404) and is idle (409 `project_busy`), then `core/orchestrator/projects.py::build_project_context` summarizes past runs and files. That context goes to `Orchestrator.create_plan(..., project_context=)` and to agents via `AgentContext.project_context` (stored on `Execution.project_context`, excluded from output). The registry and store have `project_history`/`projects`/`rename_project`. The store migrates old DBs by adding the `project_id` column.
- Streaming: `ModelGateway.stream(request)` yields `StreamEvent`s (`delta` text, then one `done` with the full `GenerateResponse`); it rejects tool requests. `ModelProvider.stream` defaults to one delta from `generate`; `ollama`/`openai`/`anthropic`/`mock` override it (`supports_streaming = True`) using `open_stream`/`sse_events`/`parse_json_line` from `providers/_http.py`.
- `core/chat/`: `Conversation` models (`instructions` = user system prompt, appended after `CHAT_SYSTEM_PROMPT` via `INSTRUCTIONS_PREAMBLE`), `ChatService.reply` (one gateway call, no tools, nothing stored on error, one turn at a time per conversation), `ChatService.begin_stream` (busy check up front, claims the conversation only once iteration starts; closing early saves a partial reply with `stopped=True`) and `ChatStore` (a `conversations` table in the same SQLite file). Router: `apps/api/routers/chat.py` (`messages/stream` is SSE: `delta` / `done` / `error`).
- Context windows: `OllamaProvider.context_window(model)` = `OLLAMA_NUM_CTX` (16384) capped at the model's trained length from `/api/show` (cached), sent as `options.num_ctx`; `ModelGateway.context_window` returns None for providers without it (cloud). Chat fits history to it via `turn_budget` / `build_messages(max_chars=)` (3 chars per token, a quarter kept for the reply) and raises `MessageTooLongError` (413) when the new message alone doesn't fit.
- `core/batch/`: `BatchManager` (background asyncio tasks, one job at a time, a retry per part, cancel, resume, `shutdown()` marks running jobs interrupted, `recover_interrupted()` at import), `BatchStore` (`batch_jobs` + `batch_parts` tables in the same SQLite file), `text.py` (`plan_chunk_chars` from the context window, `split_text`, fenced part prompts, summary merging). Router: `apps/api/routers/batch.py`. Tests: `tests/test_batch.py` (scripted provider; set `scripted.context_window` to control part size).
- Deletion: everything is deletable (`DELETE` on conversations, projects, runs, project files and batch jobs, plus delete-all for conversations, projects and batch jobs); active items are refused with 409 and skipped by delete-all. The web UI confirms through `useConfirm()` (`src/useConfirm.tsx`, the `ConfirmDialog` modal), never `window.confirm`/`alert`/`prompt`.
- `core/agents/` contains `BaseAgent` (prompt building, bounded tool loop, JSON parsing into `AgentResult`) and five specialists in `specialists.py` that only set role instructions. `default_agents()` maps `agent_type` to an agent.
  - Agents act only through a `ToolSession` passed in by the engine, never a shell or direct file or env access.
  - The tool loop allows at most `max_tool_calls` calls per task (engine default 10, env `ORCHESTRATOR_MAX_TOOL_CALLS`; tests pass 5 explicitly), run sequentially, and raises `ToolCallLimitError` past that. `AgentTrace` accumulates usage even when the run fails.
  - With no session, or a provider without `supports_tools`, an agent sends exactly the old text-only prompt and request.
  - Agents don't import `core.orchestrator`, so there's no import cycle with the engine. Shared text helpers (`extract_json_object`, `fence`) live in `core/model_gateway/text.py`.
  - Execution tests use the `AgentStub` provider in `tests/test_execution.py`. It routes planner and agent calls, and records order and peak concurrency.
  - Tool-loop tests use the tool-capable `ToolStub` in `tests/test_agent_tools.py`, which takes per-task scripts of tool-call turns and final answers.
- `core/tools/`: `Tool` (typed `input_model`, `permission`, `run` (sync or async), `redact`, `record_result`), `ToolRegistry`, `ToolSession` (checks, runs and audits each call as a `ToolInvocation`; the model gets the full result, history gets `record_result`).
  - Tools: `write_file`, `read_file`, `list_files`, `search_files`, and `run_tests`. `run_tests` is registered only when `RUNNER_URL` is set.
  - `AGENT_TOOL_ALLOWLIST` plus `AGENT_WRITE_SCOPE`: the developer writes anywhere, QA only under `tests/` (it also runs tests), the reviewer only reads, and the researcher and analyst have no tools. The engine passes the scope in `ToolContext.write_scope`.
  - `run_tests` POSTs to `apps/runner/runner.py` (stdlib HTTP server in its own container: internal network, no secrets, read-only mounts, copy-to-tmp, rlimits, timeout). Never run agent code in the API container.
  - `Workspace` confines writes to `<root>/<execution_id>/`: it validates paths, rejects symlinks, opens with `O_NOFOLLOW`, and limits files to 1 MB each and 50 per execution.
  - The root is `app.state.workspace_root` (`/app/workspace` in the container), exposed through the `get_workspace_root` dependency, which tests override with `tmp_path`.
  - Tools never get env vars, credentials or the gateway, and results never contain host paths.
  - Gateway tool contract: `ToolDefinition` / `ToolCall` / `ToolResult`, `Role.TOOL`, and `GenerateResponse.tool_calls`. Providers opt in with `supports_tools = True` (`anthropic`, `openai`, `ollama`); the gateway raises `ProviderCapabilityError` (400) for the rest. Support can depend on the model: a provider may implement `model_supports_tools(model)` (Ollama reads `capabilities` from `/api/show`), and callers (agents, engine) check `await gateway.tools_supported(provider, model)`.
  - Agents get one repair turn when their final answer isn't valid JSON: sent without tools, so JSON mode applies, with the tool calls already made summarized as text (`repair_prompt`, `_call_brief`). When a task had `write_file` but wrote nothing, the engine sets `tools_note` so the UI flags summaries that describe changes that weren't made.
  - Anthropic replays the assistant turn's raw content blocks, including thinking signatures, through the private `Message._provider_content`, which never appears in API output.
- `apps/web/src`: `api/client.ts` (the only place that calls the API) + `api/types.ts`, `lib.ts` (hash router, `useResource` fetch/poll hook, formatters), `prefs.ts` (remembered model, objective hand-over), `components.tsx`, `ModelPicker.tsx`, `pages/`. `pages/Composer.tsx` is the objective → plan review → run flow, shared by New project and the project page. Component files may export only components (react-refresh lint). No router or UI libraries. The browser calls `/api` on its own origin; Vite proxies to `VITE_API_PROXY_TARGET`.
- `workspace/` (agent files, also mounted read-only into the runner) and `storage/` (SQLite): runtime data, git-ignored.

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

Tests (pytest with `asyncio_mode = auto`, config in `apps/api/pytest.ini`). The API image includes `requirements-dev.txt`. `tests/conftest.py` points `AOC_DATABASE_PATH` at a temp file and unsets `RUNNER_URL` before `main` is imported:

```sh
docker compose exec api python -m pytest
docker compose exec runner python -m pytest -q -p no:cacheprovider /app/test_runner.py   # Git Bash on Windows: prefix MSYS_NO_PATHCONV=1
docker compose exec api python -m pytest tests/test_gateway.py::test_gateway_unknown_provider
```

Frontend (run from `apps/web`):

```sh
pnpm install
pnpm dev        # Vite dev server
pnpm build      # tsc -b && vite build (type-check + bundle)
pnpm lint       # eslint
```

In Docker, `node_modules` lives in the `web_node_modules` volume; the web container runs `pnpm install --frozen-lockfile` on start, so lockfile changes are picked up on restart.

## Notes

- `apps/web/.pnpm-store/` is a local pnpm content store that ended up inside the app directory. The root `.gitignore` excludes it.
- The git default branch is `main`, but work happens on `master`.
- uvicorn runs with `--reload` (excluding `/app/workspace` and `/app/storage`). A code change, including to tests under `apps/api`, restarts the API: running executions become `interrupted`, history stays in SQLite.
