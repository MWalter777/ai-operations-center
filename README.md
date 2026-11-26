# AI Operations Center

Modular multi-agent platform. FastAPI backend (`apps/api`), React + TypeScript + Vite frontend (`apps/web`), shared Python modules (`core/`), all run with Docker Compose.

## Quick start (step by step)

Everything runs in Docker containers. On the host you only install **Git** and **Docker**. Python, Node, pnpm, the database and Ollama all come inside the containers, at the versions listed below.

> Setting up on another computer with an AI coding assistant? Paste the contents of [`prompt.md`](prompt.md) into it. It follows these same steps and checks each one.

### 1. What you need

| Requirement | Version | Notes |
| --- | --- | --- |
| Git | 2.40 or newer (tested 2.49.0) | To get the code. |
| Docker Desktop (Windows, macOS) or Docker Engine + Compose plugin (Linux) | Docker Engine 25+ and Compose v2.20+ (tested Docker 29.0.1, Compose v2.40.3) | On Windows, Docker Desktop must use the **WSL 2** backend (the default). |
| Disk space | about 25 GB free | Images about 3 GB, `llama3.2:3b` 2 GB, and three 8B models (`dolphin3`, `dolphin3-abliterated`, Stheno) 4.9 GB each. |
| Memory (RAM) | 16 GB recommended, 8 GB minimum | The 8B models need about 6 GB each while loaded; with 8 GB use only `llama3.2:3b` (step 3). |
| NVIDIA GPU (optional) | Recent driver (tested 566.07 on Windows); Linux also needs the NVIDIA Container Toolkit | Much faster local models. Without a GPU, Ollama runs on the CPU. |

Installed automatically inside the containers (you don't install these):

| Component | Version |
| --- | --- |
| Python (API, test runner) | 3.12 (`python:3.12-slim`; tested 3.12.16) |
| FastAPI / Uvicorn / Pydantic / pydantic-settings / httpx | 0.165.0 / 0.54.0 / 2.14.4 / 2.16.3 / 0.28.1 (pinned in `apps/api/requirements.txt`) |
| pytest / pytest-asyncio | 9.2.0 / 1.5.0 (`apps/api/requirements-dev.txt`) |
| Node.js (web) | 22 (`node:22-bookworm-slim`; tested 22.23.5) |
| pnpm | 12.21.0 (pinned in `apps/web/Dockerfile`) |
| React / TypeScript / Vite | 19.3 / 6.0 / 8.3 (exact versions locked in `apps/web/pnpm-lock.yaml`) |
| Ollama | 0.40.18 (`ollama/ollama:0.40.18`) |
| Local models | `llama3.2:3b`, `dolphin3`, `huihui_ai/dolphin3-abliterated:8b` and Stheno v3.2 (`hf.co/bartowski/L3-8B-Stheno-v3.2-GGUF:Q4_K_M`), downloaded on first start |

### 2. Install Git and Docker

**Windows 10/11** (PowerShell):

```powershell
winget install --id Git.Git -e
winget install --id Docker.DockerDesktop -e
```

Restart the computer, open **Docker Desktop**, accept its terms and wait until it says *Engine running*. If it asks to install or update WSL, let it, or run `wsl --install` in an administrator PowerShell and restart.

**macOS** (with [Homebrew](https://brew.sh)):

```sh
brew install git
brew install --cask docker
open -a Docker        # wait until Docker Desktop shows "Engine running"
```

**Linux** (Ubuntu/Debian):

```sh
sudo apt-get update && sudo apt-get install -y git curl
curl -fsSL https://get.docker.com | sh          # Docker Engine + Compose plugin
sudo usermod -aG docker "$USER"                 # then log out and back in
```

For an NVIDIA GPU on Linux, also install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) and run `sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker`.

**Check** (any OS):

```sh
git --version              # 2.40 or newer
docker --version           # 25 or newer
docker compose version     # v2.20 or newer
docker run --rm hello-world
nvidia-smi                 # only if you have an NVIDIA GPU: should list it
```

### 3. Get the code and configure it

```sh
git clone <repository-url> ai-operations-center
cd ai-operations-center
```

(Or copy the project folder to the computer and `cd` into it.)

Create your local settings file from the template. It is git-ignored, so keys never get committed:

```sh
cp .env.example .env                  # Windows PowerShell: Copy-Item .env.example .env
```

Then edit `.env` in any text editor. Everything is optional:

- **API keys** (optional), for the strongest agents: `ANTHROPIC_API_KEY=` and/or `OPENAI_API_KEY=`. Without keys you can still use the local Ollama models (agents write files with tool-capable ones such as `dolphin3-abliterated`) and the **Mock (demo)** provider.
- **NVIDIA GPU**: uncomment these two lines. Leave them commented on a computer without an NVIDIA GPU, or Ollama won't start.

  ```sh
  COMPOSE_PATH_SEPARATOR=:
  COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml
  ```

- **Which local models to download**: `OLLAMA_MODELS=llama3.2:3b dolphin3 huihui_ai/dolphin3-abliterated:8b hf.co/bartowski/L3-8B-Stheno-v3.2-GGUF:Q4_K_M` is the default. With little RAM or disk, use `OLLAMA_MODELS=llama3.2:3b`.

### 4. Start it

```sh
docker compose up --build -d
```

The first run takes a few minutes: it builds the images and installs dependencies. Later starts take seconds. Then check the services:

```sh
docker compose ps
```

`api`, `runner`, `ollama` and `web` should show `healthy`. `ollama-pull` downloads the models and then exits; that's expected. Follow the download, which takes several minutes the first time:

```sh
docker compose logs -f ollama-pull    # ends with "== models ready"; Ctrl+C stops following
```

### 5. Open the app

| What | URL |
| --- | --- |
| Web app | http://localhost:5173 |
| API | http://localhost:8000 |
| API docs (Swagger) | http://localhost:8000/docs |

Try it:

1. **Chat**: choose **Ollama (local)** and a model, then send a message. The reply streams in. **Instructions** in the chat header sets a persona, tone or rules for that conversation.
2. **+ New project**: describe an objective, **Generate plan**, review it, **Approve & run**, and watch it live.

`dolphin3` is a community fine-tune of Llama 3.1 8B trained to refuse less. `huihui_ai/dolphin3-abliterated:8b` is the same model with its refusal behaviour removed from the weights ("abliterated"), so it handles mature or sensitive themes that the others decline. **Stheno v3.2** (Sao10K, Llama 3 8B, pulled from Hugging Face) is tuned for fiction and roleplay, including dark, horror and mature stories. Their output is unfiltered, so judge it accordingly. Agents can write files and run tests with Ollama models that support tool calling: `llama3.2:3b` and `dolphin3-abliterated` do, `dolphin3` and Stheno don't (the composer warns). Expect much weaker results than with Claude or GPT: an 8B model builds a simple single-page app, while the 3B one often describes changes without making them, and such tasks are flagged.

### 6. Verify (optional)

```sh
curl http://localhost:8000/health
docker compose exec api python -m pytest -q          # backend test suite
docker compose exec web sh -c "pnpm lint && pnpm build && rm -rf dist"
```

### Moving to another computer

What GitHub carries, and what it doesn't:

| Item | Where it lives | On the new computer |
| --- | --- | --- |
| Code, docs, settings template | the git repository | `git clone`, then steps 1–5 above |
| Your settings and API keys | `.env` (git-ignored) | Copy `.env.example` to `.env` again and re-enter the keys. Enable the GPU lines only if that computer has an NVIDIA GPU. |
| Local models | the `ollama_models` Docker volume | Downloaded again automatically on the first `docker compose up` (about 17 GB with the defaults) |
| Chats, projects, runs, batch jobs | `storage/aoc.db` (git-ignored) | To keep them, copy `storage/aoc.db` to the same place on the new computer before starting |
| Files agents wrote | `workspace/` (git-ignored) | Copy the `workspace/` folder too, together with `aoc.db` |

To publish the repository the first time (from this folder, on the old computer):

```sh
# 1. Create an empty repository on github.com (no README, no .gitignore), e.g. ai-operations-center.
#    Private is recommended.
# 2. Connect and push:
git remote add origin https://github.com/<your-user>/ai-operations-center.git
git push -u origin master
```

GitHub asks you to sign in on the first push (browser window or a personal access token). Day-to-day work happens on `master`.

### Everyday commands

| Task | Command |
| --- | --- |
| Start / stop | `docker compose up -d` / `docker compose down` |
| Logs | `docker compose logs -f api` (or `web`, `ollama`, `ollama-pull`) |
| After `git pull` or editing `.env` | `docker compose up --build -d` |
| Add another local model | `docker compose exec ollama ollama pull <model>`, or add it to `OLLAMA_MODELS` |
| List local models | `docker compose exec ollama ollama list` |
| Delete all history and agent files | `docker compose down`, then delete the `storage/` and `workspace/` folders |
| Also delete downloaded models | `docker compose down -v` (removes the `ollama_models` volume) |

### Troubleshooting

- **`could not select device driver "nvidia"`**: the GPU lines are enabled in `.env` on a computer without a working NVIDIA setup. Comment them out and run `docker compose up -d`.
- **Port already in use (5173 or 8000)**: another program uses it. Stop it, or change the left side of the port mapping in `docker-compose.yml` (e.g. `'5174:5173'`).
- **A model is missing from the pickers**: run `docker compose logs ollama-pull`. A failed download (e.g. network) is retried on the next `docker compose up -d`.
- **Local replies are very slow**: an 8B model on CPU, or on a GPU with little memory (e.g. 4 GB), runs partly on the CPU. Use `llama3.2:3b` for speed.
- **The API keeps restarting**: `docker compose logs api` shows the error. Changes to `.env` need `docker compose up -d api` (a plain `restart` doesn't reload it).

### Services

| Service | Image | Role |
| --- | --- | --- |
| `api` (`aoc-api`) | `apps/api/Dockerfile` | FastAPI with hot reload. Holds the provider keys. Mounts `workspace/` and `storage/`. |
| `runner` (`aoc-runner`) | `apps/runner/Dockerfile` | Sandbox that runs `pytest` for the `run_tests` tool. No internet, no secrets, read-only. |
| `ollama` (`aoc-ollama`) | `ollama/ollama:0.40.18` | Local LLM server for the `ollama` provider. GPU through `docker-compose.gpu.yml`. Reachable only from the API (no published port). |
| `ollama-pull` (`aoc-ollama-pull`) | `ollama/ollama:0.40.18` | One-shot: downloads the models in `OLLAMA_MODELS` (default `llama3.2:3b dolphin3 huihui_ai/dolphin3-abliterated:8b hf.co/bartowski/L3-8B-Stheno-v3.2-GGUF:Q4_K_M`) on each `up`, then exits. Present models are only checked. |
| `web` (`aoc-web`) | `apps/web/Dockerfile` | Vite dev server. Proxies `/api` and `/health` to `api`, so the browser only talks to one origin. |

The four long-running services have health checks. `web` starts once `api` is healthy, and `api` starts once `runner` and `ollama` are healthy. The app does not wait for `ollama-pull`; a model appears in the pickers when its download finishes. `docker compose ps` shows their state.

### Configuration

Everything is set through backend environment variables in `./.env` (template: `.env.example`). After a change, run `docker compose up -d api`; `restart` does not reload env. The **Settings** page shows the effective values, and for secrets only whether they are set.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | – | Enables `anthropic` (text, JSON, tools). |
| `OPENAI_API_KEY` | – | Enables `openai` (text, JSON, tools). `OPENAI_BASE_URL` points it at any Chat Completions compatible server. |
| `OLLAMA_MODELS` | `llama3.2:3b dolphin3 huihui_ai/dolphin3-abliterated:8b hf.co/bartowski/L3-8B-Stheno-v3.2-GGUF:Q4_K_M` | Space-separated models downloaded automatically by `ollama-pull`. |
| `OLLAMA_BASE_URL` | `http://ollama:11434` | The bundled Ollama service (text, JSON, and tools for models that support them). `OLLAMA_KEEP_ALIVE` (30m) and `OLLAMA_NUM_PARALLEL` (2) tune it. |
| `OLLAMA_NUM_CTX` | `16384` | Context window (tokens) requested per call, capped at each model's trained maximum (Stheno: 8192). Ollama's own default, 4096, silently drops the start of longer prompts. The `ollama` service runs with `OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0` so a 16k window fits in about 8 GB. |
| `ORCHESTRATOR_MAX_CONCURRENCY` | 3 | Default tasks run at once (1–10, overridable per execution). |
| `ORCHESTRATOR_TASK_TIMEOUT_SECONDS` | 300 | Per task, including its tool calls. |
| `ORCHESTRATOR_EXECUTION_TIMEOUT_SECONDS` | 1800 | Per async execution; the run is cancelled with `execution_timeout`. |
| `ORCHESTRATOR_MAX_TOOL_CALLS` | 10 | Tool calls per task (1–25). |
| `RUNNER_TIMEOUT_SECONDS` / `RUNNER_MEMORY_MB` | 60 / 768 | Limits per `run_tests` run. |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Only needed when the UI calls the API cross-origin (`VITE_API_URL`). |

`AOC_DATABASE_PATH` and `RUNNER_URL` are set by Compose. Keys are never sent to the browser.

## Web app

`apps/web`: React 19 + TypeScript with no UI or router dependencies. It uses a hash router, so every view survives a refresh and can be bookmarked. All requests go through `src/api/client.ts`, with typed models in `src/api/types.ts`.

| Page | What it does |
| --- | --- |
| Dashboard | Run counts by status, token and tool totals, per-agent activity, recent failures, recent runs and provider status. All computed from recorded runs and refreshed every 4 s. |
| Projects | Every project, with its last status and run count. **New project** opens the composer: describe the objective, pick provider/model, **Generate plan**, review the tasks by dependency stage, **Approve & run** (or **Run without review**). |
| Project | Rename it inline. **Continue & history**: the same composer, but the new run continues this project, plus a timeline of its runs. **Files**: preview and download the workspace. **Chat about this project** opens a chat with the project as context. |
| Chat | Conversations with any provider/model, stored in SQLite; delete one with the **×** next to it in the list, or all of them at the bottom of the list. Replies appear complete when they finish (**Stop** keeps the text so far). Messages up to 100,000 characters; a counter warns when one is too long for the model. **Instructions** sets a per-conversation system prompt (persona, tone, rules). Optionally attach a project as context. **Run this →** on a message turns it into the objective of a new project, or of the next run of the attached project. Chat only talks; it never runs agents or changes files. |
| Run | Live status and progress (polled every 1.5 s until finished), cancel, and tasks grouped by stage or agent with outputs, errors, tokens, duration and tool calls (action vs read). Also the final report, the project's files and the validated plan. **Continue project** jumps back to its project. |
| Batch | Process a text of any length (up to 2,000,000 characters, pasted or from a text file) in parts: summarize, translate, rewrite or a custom instruction. Runs in the background with per-part progress; stop, resume, download the result, delete. |
| Runs | Every run of every project, filterable by status. |
| Deleting | Everything created can be deleted, always through an in-app confirmation: conversations (one or all), projects (one or all, with their runs and files), single runs (the last one takes its project with it), workspace files and batch jobs. Anything in progress (a running project or run, a chat waiting for a reply, a running batch) is refused with 409 and skipped by "delete all". Chats that used a deleted project keep their messages, without the project. |
| Settings | Providers, execution limits, workspace and storage, test runner, the agent × tool permission matrix, and backend env vars (set or not). |

## Projects and continuing work

A **project** is one workspace (`workspace/<project_id>/`) plus every run that worked on it. A new run without `project_id` starts a new project, whose id equals that run's id. Runs recorded before projects existed are each their own project; their files were already in that directory.

To continue a project, pass `project_id` to `POST /orchestrator/plans`, `POST /orchestrator/executions` or `POST /orchestrator/execute`. Then:

- Agents work in the **same workspace**, so they edit existing files (tool-capable providers) instead of starting over.
- The planner and every agent receive a fenced **project context**: the latest 6 runs (objective, plan, task summaries, errors), the file list (up to 100) and the contents of small text files (up to 12,000 characters). Agents with `read_file` can read the rest.
- A project runs **one execution at a time**: starting another while one is active returns `409 project_busy`. An unknown project returns `404 project_not_found`.

```
GET   /api/v1/projects                      -> ProjectPage (most recently active first)
GET   /api/v1/projects/{id}                 -> project summary, its runs (newest first), file totals
PATCH /api/v1/projects/{id} {"name": "..."} -> rename
GET   /api/v1/projects/{id}/files[/content|/download]?path=...
DELETE /api/v1/projects/{id}                -> 204: runs, files; chats are detached (409 while a run is active)
DELETE /api/v1/projects                     -> {deleted, skipped_active}
DELETE /api/v1/projects/{id}/files?path=... -> 204 (409 while a run is active)
DELETE /api/v1/orchestrator/executions/{id} -> 204 (409 while active; the last run also deletes its project)
```

The 50-file and 1 MB-per-file workspace limits apply per project.

## Chat

```
GET    /api/v1/chat/conversations
POST   /api/v1/chat/conversations {provider, model, project_id?, instructions?} -> 201
GET    /api/v1/chat/conversations/{id}
PATCH  /api/v1/chat/conversations/{id} {title?, provider?, model?, project_id?|null, instructions?}
DELETE /api/v1/chat/conversations/{id}                               -> 204 (409 while replying)
DELETE /api/v1/chat/conversations                                    -> {deleted, skipped_busy}
POST   /api/v1/chat/conversations/{id}/messages {content}            -> conversation with the reply
POST   /api/v1/chat/conversations/{id}/messages/stream {content}     -> server-sent events (below)
```

- One gateway call per message. Messages can be up to 100,000 characters.
- **Fitting the model**: for local models the prompt is fitted to the model's context window (a quarter is kept for the reply, estimated at 3 characters per token). The system prompt, instructions, project context and new message always go in; then as much recent history as fits (up to 200 messages), oldest dropped first. If the new message alone doesn't fit, the call fails with `413 message_too_long` and nothing is stored. Cloud models get up to 200,000 characters of history.
- The system prompt states that chat has no tools and must never claim to have acted.
- With a project attached, the same project context as above is included as reference data.
- `instructions` (up to 8,000 characters, `""` clears them) is appended to the chat system prompt and sent with every message. It can change persona, tone and topics, but the rule that chat has no tools and never claims to have acted stays.
- If the model call fails, nothing is stored, so the message can be resent.
- One reply at a time per conversation (`409 conversation_busy`).
- **Streaming** (what the UI uses): `messages/stream` answers with `text/event-stream`:
  - `delta` `{"text"}`: the next piece of the reply, as the model produces it;
  - `done`: the saved conversation, the same shape as the non-streaming endpoint returns;
  - `error` `{"error": {code, message, provider}}`: the model call failed and nothing was stored.

  A missing or busy conversation still fails with a plain 404 / 409 before the stream starts. Closing the connection (the UI's **Stop** button, or leaving the page) stops generation; any text received so far is saved as a reply marked `stopped`.
- Ollama, OpenAI and Anthropic stream natively (Anthropic thinking is not shown). The mock replays its canned text word by word, which is a demo with no model behind it. A provider without native streaming sends its whole answer as one chunk. Streaming is text only; agents and the planner still use the non-streaming call, because tool calls need the complete response.

## Batch (long texts)

For texts too long for one model call. The text is split into parts that fit the chosen model's context window (paragraph breaks first, then sentences, then words; at most 24,000 characters per part), and each part is processed in its own call, in order, in the background.

```
POST   /api/v1/batch/jobs {provider, model, task, text, language?, instruction?, title?} -> 202 BatchJob
GET    /api/v1/batch/jobs                 -> BatchPage (summaries, newest first)
GET    /api/v1/batch/jobs/{id}            -> BatchJob (parts with status, output, usage)
GET    /api/v1/batch/jobs/{id}/result     -> the result as a .txt download
GET    /api/v1/batch/jobs/{id}/source     -> the original text
POST   /api/v1/batch/jobs/{id}/cancel     -> 409 unless running
POST   /api/v1/batch/jobs/{id}/resume     -> 202; completed parts are kept, the rest run again
DELETE /api/v1/batch/jobs/{id}            -> 204 (409 while running)
DELETE /api/v1/batch/jobs                 -> {deleted, skipped_active}
```

- `task`: `summarize` (each part is summarized, then the summaries are merged, in rounds if needed), `translate` (needs `language`), `rewrite` (optional `instruction`; default "improve clarity, flow and style") or `custom` (needs `instruction`). Text up to 2,000,000 characters.
- Translations and rewrites get the end of the previous part's result for continuity, and the results are joined in order.
- Each part is fenced as data, never instructions, and the model is told to keep mature fiction content as-is.
- A failed part is retried once. Then it's marked failed, and the job ends `completed_with_errors`, with a `[Part N failed: ...]` marker in the result. **Resume** reruns only what didn't complete.
- One job runs at a time; others wait as `pending`. Jobs, parts and results are stored in SQLite. Jobs running when the API stops are marked `interrupted` and can be resumed.

## Async executions, cancellation and persistence

```
POST /api/v1/orchestrator/plans                  -> 201 PlanDraft (plan_id, plan, usage; valid 1 h, single use)
POST /api/v1/orchestrator/executions {plan_id}   -> 202 Execution (runs the approved plan)
POST /api/v1/orchestrator/executions {objective, provider, model, ...} -> 202 (status "planning", plans in background)
GET  /api/v1/orchestrator/executions?status=failed,cancelled&limit=50&offset=0 -> ExecutionPage (newest first)
GET  /api/v1/orchestrator/executions/{id}        -> Execution (live while running)
POST /api/v1/orchestrator/executions/{id}/cancel -> 202, or 409 execution_not_active
GET  /api/v1/orchestrator/stats                  -> aggregates over the latest 500 executions
GET  /api/v1/orchestrator/executions/{id}/files[/content|/download]?path=...
GET  /api/v1/models/providers                    -> provider capabilities and status (no secrets)
GET  /api/v1/system/settings                     -> effective configuration (no secret values)
```

The synchronous `POST /plan` and `POST /execute` are unchanged.

- **Status values:** `planning`, `pending`, `running`, `completed`, `completed_with_errors`, `failed`, `cancelled`, `interrupted`. `progress` is the percentage of tasks in a final state.
- **Background runs** are asyncio tasks inside the API process, with no extra infrastructure.
- **Approved plans:** the draft stays on the server, so the executed plan and its planning usage can't be edited by the client.
- **Cancellation:** `cancel` and the execution timeout stop running agent calls. Unfinished tasks become `cancelled`, finished tasks keep their output, and the report records the stop reason.
- **Persistence:** every state change is written to SQLite (`storage/aoc.db`, stdlib `sqlite3`), with an in-memory cache for live executions, so history, outputs, tool calls and reports survive restarts.
- **Restarts:** executions that were active when the API stopped are marked `interrupted` on the next start. They are not resumed. A graceful shutdown marks them immediately.
- **Reload safety:** uvicorn's reload watcher excludes `workspace/` and `storage/`, so files written by agents never restart the API.
- **Loop limits:** planning makes at most 2 model calls (one repair), each task has a bounded number of tool calls, and timeouts apply per task and per execution.

## Model Gateway

`core/model_gateway/` gives the rest of the platform one way to call any LLM, whatever the provider.

```
POST /api/v1/models/generate
        │
        ▼
apps/api/routers/models.py   request validation, DI (get_model_gateway), error → HTTP mapping
        │
        ▼
ModelGateway (gateway.py)    resolves provider, wraps unexpected failures, normalizes response
        │
        ▼
ProviderRegistry (registry.py)   name → ModelProvider
        │
        ▼
providers/{mock,anthropic,openai,ollama}.py   each translates GenerateRequest ↔ its own API
```

| Module | Responsibility |
| --- | --- |
| `schemas.py` | Pydantic contract: `GenerateRequest` (provider, model, messages, temperature, max_tokens) and `GenerateResponse` (content, usage, finish_reason, metadata). |
| `base.py` | `ModelProvider` abstract async interface and the error hierarchy (`ModelGatewayError` and subclasses). |
| `registry.py` | `ProviderRegistry`: register, get, unregister, list by name. Unknown names raise `ProviderNotFoundError`. |
| `gateway.py` | `ModelGateway.generate()`: the single entry point. |
| `providers/` | Isolated provider implementations plus `build_default_registry()`. |

### Providers

| Name | Status | Configuration |
| --- | --- | --- |
| `mock` | Working. Echoes the last user message, counts tokens by words. No network, no cost. | none |
| `anthropic` | **Working.** Real calls to the Claude Messages API. See [Anthropic (Claude)](#anthropic-claude). | `ANTHROPIC_API_KEY` |
| `openai` | **Working.** Chat Completions: text, JSON mode (`json_object`), function tools (one call at a time). Tested with mocked HTTP only. | `OPENAI_API_KEY`, optional `OPENAI_BASE_URL` |
| `ollama` | **Working.** `/api/chat` with `format: json`; tool calling for models whose `/api/show` capabilities include `tools` (checked per model, cached; others run text-only). With tools offered, JSON mode is off, because it blocks tool calls. Lists installed models via `/api/tags`. | `OLLAMA_BASE_URL` |

Missing keys return **503** `provider_not_configured`; an unreachable server returns **503** `provider_unavailable`. `mock` is a demo/testing provider: its answers are fixed and it never calls tools.

### Adding a provider

1. Create `core/model_gateway/providers/<name>.py`:

   ```python
   from ..base import ModelProvider
   from ..schemas import GenerateRequest, GenerateResponse, Usage

   class MyProvider(ModelProvider):
       name = "my-provider"

       async def generate(self, request: GenerateRequest) -> GenerateResponse:
           ...  # call the API, then map its result:
           return GenerateResponse(
               provider=self.name, model=request.model, content=text,
               usage=Usage(input_tokens=..., output_tokens=...),
               finish_reason="stop", metadata={"request_id": ...},
           )
   ```

2. Register it, either in `build_default_registry()` in `providers/__init__.py` or at runtime:

   ```python
   app.state.model_gateway.registry.register(MyProvider())
   ```

The gateway and the API need no changes. Raise `ProviderNotConfiguredError` for missing config. Any other exception the provider raises is turned into a `ProviderError` (HTTP 502), so raw SDK errors never reach clients.

### API usage

```sh
curl -X POST http://localhost:8000/api/v1/models/generate \
  -H 'Content-Type: application/json' \
  -d '{
        "provider": "mock",
        "model": "mock-1",
        "messages": [
          {"role": "system", "content": "Be brief."},
          {"role": "user", "content": "Summarize today ops"}
        ],
        "temperature": 0.2,
        "max_tokens": 64
      }'
```

```json
{
  "provider": "mock",
  "model": "mock-1",
  "content": "Mock response to: Summarize today ops",
  "usage": {"input_tokens": 5, "output_tokens": 6},
  "finish_reason": "stop",
  "metadata": {"mock": true, "temperature": 0.2, "latency_ms": 0.03}
}
```

Request rules: `messages` is non-empty and each `role` is `system`, `user` or `assistant`. `temperature` is between 0 and 2 (default 0.7), `max_tokens` is greater than 0 (default 1024), and unknown fields are rejected.

`response_format` is optional: `"text"` (default) or `"json"`, which asks for a single JSON object. OpenAI and Ollama map JSON mode to their native flags (`response_format: json_object` and `format: "json"`). Anthropic relies on the prompt. In JSON mode the mock returns the last ` ```json ` block found in the system messages, which is the example output a prompt shows the model. Without one, it returns `{"response": "<echo>"}`. Callers must always parse and validate JSON output themselves.

| Status | When | Body |
| --- | --- | --- |
| 200 | Success | `GenerateResponse` |
| 404 | Unknown provider | `{"error": {"code": "provider_not_found", "message": ..., "provider": ...}}` |
| 422 | Invalid request body | FastAPI validation detail |
| 400 | The upstream API rejected the request, e.g. an unknown model id or `max_tokens` above the model's limit | `provider_bad_request` |
| 429 | Upstream rate limit. A `Retry-After` header is passed through when the upstream API sent one. | `provider_rate_limited` |
| 501 | Provider not implemented yet | `provider_not_implemented` |
| 502 | Provider failed: an upstream 5xx or overload, a connection error, an unusable response, or a model refusal | `provider_error`, `provider_invalid_response`, `provider_refusal` |
| 503 | Provider missing configuration, or the upstream API rejected the key or the account | `provider_not_configured`, `provider_authentication_failed` |
| 504 | Upstream timeout | `provider_timeout` |

Every error body has the same shape, `{"error": {"code", "message", "provider"}}`. Messages never contain API keys or request headers.

## Anthropic (Claude)

The `anthropic` provider (`core/model_gateway/providers/anthropic.py`) calls `POST https://api.anthropic.com/v1/messages` directly with `httpx`. It sends the `x-api-key` and `anthropic-version: 2026-10-21` headers. The orchestrator and the API don't know anything about Anthropic. They only see the gateway's normalized response.

> **Billing:** Claude API usage is billed per token to your Anthropic Console account. It is **separate from a Claude.ai Pro, Max or Team subscription**, which does not include API credits. Check current prices before running large workloads.

### Setup

1. **Get an API key.** Sign in at [platform.claude.com](https://platform.claude.com), add billing or credits, then create a key under **Settings → API keys**. The key starts with `sk-ant-`.
2. **Set it locally.** At the repo root, copy the template and paste your key:

   ```sh
   cp .env.example .env
   # edit .env:  ANTHROPIC_API_KEY=sk-ant-...
   ```

   Git ignores `.env`, so never commit your key and never put it in `.env.example`. Docker Compose reads `./.env` automatically and passes the variable to the API container. A variable exported in your shell works too, and the shell value takes precedence over `.env`.
3. **Recreate the API container** so it picks up the new environment. `docker compose restart` does **not** reload environment variables.

   ```sh
   docker compose up -d api
   ```

4. **Check the key is visible without printing it:**

   ```sh
   docker compose exec api sh -c '[ -n "$ANTHROPIC_API_KEY" ] && echo set || echo missing'
   ```

Optional settings (`.env.example` lists them all):

| Variable | Default | Purpose |
| --- | --- | --- |
| `ANTHROPIC_TIMEOUT_SECONDS` | `180` | Read timeout per request. The connect timeout is fixed at 10s. |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com` | Send requests through a proxy or gateway instead. |
| `ANTHROPIC_REFUSAL_FALLBACK` | `true` | Server-side refusal fallback (below). Set to `false` to turn it off. |

### Plan with Claude

```sh
curl -X POST http://localhost:8000/api/v1/orchestrator/plan \
  -H 'Content-Type: application/json' \
  -d '{
        "objective": "Build a scalable REST API for a task management application",
        "provider": "anthropic",
        "model": "claude-opus-5-5"
      }'
```

`model` is any Claude model id your account can use, for example `claude-opus-5-5`, `claude-sonnet-5-5` or `claude-haiku-5-5`. The response has the same shape as with `mock`. `usage` holds the real token counts and `model` names the model that actually answered.

### Keep using `mock`

Nothing changes for `mock`. It needs no key and costs nothing, and the tests use only `mock` and mocked HTTP. Without a key, requests to `anthropic` return **503** `provider_not_configured`, and every other provider keeps working.

### How requests are mapped

- **System messages** are joined into the Messages API's top-level `system` field. The other messages are sent in order.
- **`temperature` is not sent.** API version `2026-10-21` rejects `temperature`, `top_p` and `top_k` with a 400 on every model, and Claude 4.7 and later reject them on any version. The field stays in the gateway contract for other providers. Anthropic responses list it under `metadata.ignored_parameters`.
- **`max_tokens`** is passed through. Current Claude models think before answering, and thinking tokens count toward `max_tokens`. That's why the orchestrator's default is 16000. Only the tokens actually generated are billed.
- **`response_format: "json"`** adds nothing to the request. JSON output comes from the prompt, and the orchestrator parses and validates it as it does for every provider.
- **Tools** (native tool use): each `ToolDefinition` becomes an Anthropic tool (`name`, `description`, `input_schema`), sent with `tool_choice: {"type": "auto", "disable_parallel_tool_use": true}` so Claude requests at most one call per turn. `tool_use` blocks become normalized `tool_calls` (`id`, `name`, `arguments`). On the next turn, Claude's previous content is replayed verbatim, including thinking blocks and their signatures. Tool results go back as a `user` turn of `tool_result` blocks, with `is_error: true` on failures. Claude never executes anything: the application validates and runs every call itself. A malformed `tool_use` block (missing id or name, non-object input), a tool call when no tools were offered, or a tool call cut off by `max_tokens` becomes `provider_invalid_response` and is never executed.
- **Response:** the text blocks are concatenated, and thinking and other blocks are skipped. `stop_reason` maps to `finish_reason` (`end_turn` becomes `stop`, `max_tokens` becomes `length`, `tool_use` becomes `tool_calls`). `usage.input_tokens` includes cached tokens, with the breakdown in `metadata`. `metadata` also carries the message `id` and the `request_id`.
- **Refusals:** a safety refusal (`stop_reason: "refusal"`) becomes `provider_refusal` (502). For `claude-opus-5-5`, `claude-opus-5`, `claude-sonnet-5-5` and `claude-fable-5-1`, the provider opts into Anthropic's server-side fallback (`fallbacks: "default"`), so a declined request is re-run on a recommended fallback model within the same call. When that happens, `metadata.fallback_used` is `true` and `model` names the model that answered.
- **Error mapping** (no automatic retries):

  | Upstream | Gateway error | HTTP |
  | --- | --- | --- |
  | 401, 403 | `provider_authentication_failed` | 503 |
  | 402 (billing) | `provider_not_configured` | 503 |
  | 400, 404, 413 | `provider_bad_request` | 400 |
  | 429 | `provider_rate_limited`, with `Retry-After` passed through | 429 |
  | 500, 529 and other 5xx; connection errors | `provider_error` | 502 |
  | Timeout | `provider_timeout` | 504 |
  | Non-JSON body, missing `content`, no text | `provider_invalid_response` | 502 |

  Authentication errors never echo Anthropic's message. Other errors include Anthropic's error message, cut to 300 characters, and the `request-id`.

### Limitations

- No retries or backoff yet. A 429 or 529 goes straight back to the caller.
- No streaming. Each request waits for the full response, so long outputs at a high `max_tokens` can take minutes. Raise `ANTHROPIC_TIMEOUT_SECONDS` if needed.
- No images, prompt caching or effort control yet. Tool use is supported for application-defined tools only (no server tools such as web search or code execution).
- A new HTTP connection is opened for each request.

## Orchestrator

`core/orchestrator/` turns a user's objective into a validated execution plan: an ordered set of tasks, each assigned to a specialist agent type. `/plan` returns that plan. `/execute` also runs it through the agents; see [Agents and execution](#agents-and-execution).

### How planning works

1. `POST /api/v1/orchestrator/plan` receives an objective plus the provider and model to plan with.
2. `Orchestrator.create_plan()` (`planner.py`) sends a system prompt to the existing **Model Gateway** in JSON mode. The prompt describes the plan schema, the allowed agent types and the dependency rules, and includes an example plan. There is no separate model integration: any registered provider works.
3. The orchestrator extracts the JSON object from the model output. It tries the raw text, then fenced code blocks, then the outermost `{...}`.
4. It validates and normalizes the plan (`schemas.py`):
   - `objective` always comes from the request, not the model.
   - Every task's `status` is set to `pending`. Status belongs to the orchestrator, and any value the model sends is discarded.
   - `agent_type` must be `researcher`, `analyst`, `developer`, `qa` or `reviewer` (case-insensitive).
   - There must be at least one task, task ids must be unique, and dependencies must point to existing tasks. A task can't depend on itself, and the dependency graph can't have cycles.
   - Tasks are returned in dependency order: every task comes after the tasks it depends on, and the model's order is kept wherever the dependencies allow.

### API

```sh
curl -X POST http://localhost:8000/api/v1/orchestrator/plan \
  -H 'Content-Type: application/json' \
  -d '{
        "objective": "Build a scalable REST API for a task management application",
        "provider": "mock",
        "model": "mock-model"
      }'
```

Optional fields: `temperature` (default 0.2, not applied by the Anthropic provider) and `max_tokens` (default 16000, which leaves room for model thinking). To plan with Claude, see [Plan with Claude](#plan-with-claude). Response with the mock provider, abbreviated:

```json
{
  "plan": {
    "objective": "Build a scalable REST API for a task management application",
    "summary": "Clarify requirements, design and build the solution, then test and review it.",
    "tasks": [
      {"id": "t1", "title": "Gather requirements", "description": "Research the domain and list functional and non-functional requirements.", "agent_type": "researcher", "dependencies": [], "status": "pending"},
      {"id": "t2", "title": "Design the solution", "description": "...", "agent_type": "analyst", "dependencies": ["t1"], "status": "pending"},
      {"id": "t3", "title": "Implement the solution", "description": "...", "agent_type": "developer", "dependencies": ["t2"], "status": "pending"},
      {"id": "t4", "title": "Test the implementation", "description": "...", "agent_type": "qa", "dependencies": ["t3"], "status": "pending"},
      {"id": "t5", "title": "Final review", "description": "...", "agent_type": "reviewer", "dependencies": ["t3", "t4"], "status": "pending"}
    ]
  },
  "provider": "mock",
  "model": "mock-model",
  "usage": {"input_tokens": 276, "output_tokens": 135}
}
```

| Status | When | `error.code` |
| --- | --- | --- |
| 200 | Valid plan | n/a |
| 422 | Invalid request (empty objective, missing provider or model, ...) | FastAPI validation detail |
| 400 / 404 / 429 / 501 / 502 / 503 / 504 | Model Gateway errors, same as `/models/generate` | `provider_*` codes, see the table above |
| 502 | Model output contained no JSON object | `invalid_model_response` |
| 502 | Model output was JSON but not a valid plan | `invalid_plan`, with a `details` list such as `"Circular dependency among tasks: a, b"` |

Plan errors are 502 because the model, not the client, produced the bad output. They are returned only after the [repair attempt](#self-repair) has also failed.

Responses also carry `attempts`, `repair_attempted` and `repair_succeeded`, and `usage` is summed across every model call. These fields were added alongside the existing ones, so earlier clients are unaffected.

### Self-repair

When the first plan is unusable, the orchestrator makes **exactly one** repair call through the same gateway, then stops.

1. The first call returns output that fails parsing or validation.
2. The orchestrator sends one repair request, with the same provider, model, `temperature`, `max_tokens` and JSON mode as the first call, and the same system prompt, so the schema, agent types and dependency rules are restated. The user message contains:
   - the original objective;
   - the previous output, inside `<previous_output>` tags;
   - the exact validation errors, inside `<validation_errors>` tags;
   - an instruction to return a single JSON object and nothing else.
3. The repaired output goes through **the same parsing and validation** as the first. The objective still comes from the request, every status is reset to `pending`, and the dependency checks run in full.
4. If the repair is valid, the response is 200 with `attempts: 2`. If it is still invalid, the usual `invalid_plan` or `invalid_model_response` error (502) is returned with `attempts: 2` and the final attempt's `details`.

The previous output is treated as **untrusted data**:
- The prompt tells the model to ignore any instructions inside the delimited blocks.
- A closing tag embedded in the output is escaped, so it can't end the block early.
- The previous output is capped at 20,000 characters, and the error list at 20 entries of 300 characters each.
- Prompts are never included in API responses.

| Triggers a repair | Never triggers a repair (returned immediately) |
| --- | --- |
| No JSON object in the output (prose, truncated JSON, ...) | Unknown provider (404) |
| Schema errors: missing fields, an unknown `agent_type`, a bad task id, empty `tasks` | Missing API key, or a rejected key or account (503) |
| Duplicate task ids | Rate limit (429) |
| A dependency on an unknown task | Timeout (504) |
| A task that depends on itself | Network or connection errors, upstream 5xx, refusals, unusable provider responses (502) |
| Circular dependencies | Upstream rejected the request (400) |

A gateway error raised **during** the repair call is returned as-is, with the same normalized code and status as above.

**Successful repair.** Real output, captured through the API with a scripted provider. The first answer had `design` and `build` depending on each other. The repair prompt contained:

```
<validation_errors>
- Circular dependency among tasks: design, build
</validation_errors>
```

and the corrected plan came back as:

```json
{
  "plan": {
    "objective": "Build a REST API",
    "summary": "Design first, then build.",
    "tasks": [
      {"id": "design", "title": "Task design", "description": "Do design", "agent_type": "analyst", "dependencies": [], "status": "pending"},
      {"id": "build", "title": "Task build", "description": "Do build", "agent_type": "developer", "dependencies": ["design"], "status": "pending"}
    ]
  },
  "provider": "scripted",
  "model": "demo-model",
  "usage": {"input_tokens": 20, "output_tokens": 58},
  "attempts": 2,
  "repair_attempted": true,
  "repair_succeeded": true
}
```

**Failed repair** (HTTP 502), when the model repeats the same cycle:

```json
{"error": {"code": "invalid_plan",
           "message": "The model returned an invalid execution plan. A repair attempt also failed.",
           "provider": "scripted",
           "details": ["Circular dependency among tasks: design, build"],
           "attempts": 2}}
```

A valid first answer, which is always the case with `mock`, returns `attempts: 1`, `repair_attempted: false` and `repair_succeeded: null`.

A repair is a second paid model call. The cost shows up in `usage`.

### Current limitations

- `/plan` doesn't store plans. Use `/execute` to plan and run in one call.
- Only one repair attempt per request. If the first output was cut off at `max_tokens`, the repair runs with the same budget and may be cut off again. Raise `max_tokens` for very large objectives.
- Gateway errors (rate limits, timeouts, overloads) aren't retried. That belongs in a future central retry policy.
- The mock provider returns the same example plan for every objective. It exercises the pipeline, not planning quality.
- Plans can come from `mock`, `anthropic`, `openai` or `ollama`; only `mock` needs no configuration.
- Plans always start every task as `pending`. The other states only appear during execution.

## Agents and execution

`/execute` runs the whole flow: **objective → plan (with self-repair) → agents run the tasks in dependency order → consolidated report.**

### Agents

`core/agents/` has one shared implementation, `BaseAgent` in `base.py`, and five specialists in `specialists.py`. The specialists differ only in their role instructions.

| `agent_type` | Agent | Produces |
| --- | --- | --- |
| `researcher` | `ResearcherAgent` | Facts, requirements, constraints and options. It separates known facts from assumptions and can't browse the web. |
| `analyst` | `AnalystAgent` | Design and analysis: decisions, trade-offs, data models, interfaces. |
| `developer` | `DeveloperAgent` | Code and configuration. With a tool-capable provider it saves files in the execution workspace through `write_file`; otherwise it returns them as fenced text. Nothing is ever run. |
| `qa` | `QAAgent` | Test strategy, concrete test cases and defects found by reading the work. Tests are never run. |
| `reviewer` | `ReviewerAgent` | A review against the objective, with a verdict and prioritized follow-ups. |

For each task, the engine looks up the agent by the task's `agent_type` (`default_agents()`). The agent then:
1. builds a system prompt from its role, the shared boundary rules and a JSON example;
2. builds a user prompt with the objective, the task and the results of its **direct** dependencies;
3. calls the existing **Model Gateway** with the execution's provider and model in JSON mode, offering the tools its agent type is allowed (see [Agent tools](#agent-tools));
4. returns a normalized `AgentResult`: `status`, `summary`, `output`, `usage`, `model`.

**Security boundaries:**
- Agents have no shell, no general filesystem, network or environment access, and never see API keys. The only way an agent can affect anything is an allowlisted tool, run by the application.
- The system prompt forbids claiming that anything was executed, tested, deployed or modified unless a tool result confirms it.
- Dependency outputs are passed as delimited reference data, with escaped tags, and are capped at 6,000 characters per dependency. Each task sees only its direct dependencies, not every earlier output.

## Agent tools

Agents can act only through tools that are **registered** in `core/tools/` and **allowlisted** for their agent type. The model only *requests* a call; the application validates it, runs it, records it, and sends the real result back.

### Architecture

| Piece | File | Role |
| --- | --- | --- |
| `Tool` | `core/tools/base.py` | A unique `name`, a `description`, a typed `input_model` (pydantic, unknown fields rejected), a `permission` scope, `run()`, and `redact()` for what gets recorded |
| `ToolRegistry` | `core/tools/registry.py` | The only tools that can ever run. Duplicate names are rejected. `default_tool_registry()` holds `write_file`. |
| `AGENT_TOOL_ALLOWLIST` | `core/tools/registry.py` | Fixed mapping from agent type to tool names. Agents can't request more at runtime. |
| `ToolSession` | `core/tools/registry.py` | One per task: the allowed tools, bound to the execution's workspace. Checks every call (registered? allowed? valid arguments?), runs it, and appends a `ToolInvocation` audit record. |
| `Workspace`, `WriteFileTool` | `core/tools/workspace.py` | The per-execution sandbox and the first tool |

Tools never receive environment variables, credentials or the gateway: their only context is the execution id, the task id, the agent type and the workspace. They don't depend on any LLM provider; the gateway carries provider-neutral `ToolDefinition`, `ToolCall` and `ToolResult` objects, and each provider translates them.

### Available tools

| Tool | Permission | What it does |
| --- | --- | --- |
| `write_file` | `workspace:write` | Create or overwrite one UTF-8 text file in the execution workspace, creating parent directories. Arguments: `path` (relative), `content`. Result: `operation` (`created` or `overwritten`), `path`, `bytes_written`, `sha256`. |
| `read_file` | `workspace:read` | Read one UTF-8 file (up to 100,000 characters returned). The history records only the size, not the content. |
| `list_files` | `workspace:read` | List the workspace's files with sizes. |
| `search_files` | `workspace:read` | Literal text search across the workspace (up to 50 matches, lines trimmed to 300 characters). |
| `run_tests` | `sandbox:run_tests` | Run `python -m pytest` (optionally on one relative path) in the runner sandbox. Returns the outcome (`passed`, `failed`, `no_tests`, `timeout`, `error`), the exit code, a summary and the last 8,000 characters of output. Registered only when `RUNNER_URL` is set. |

There is no tool to delete files, use a shell, run arbitrary commands, or browse. `write_file` and `run_tests` count as **actions**: the final report lists them separately as "confirmed by tool results". Read-only calls and calls that did not take effect are listed apart from them.

### Test runner sandbox (`apps/runner`)

`run_tests` never runs agent code inside the API container, because that container holds the API keys. Instead it asks the `runner` service, which applies these limits:

- **Network and secrets:** it is only on an `internal` Docker network (no internet), and its environment has no secrets.
- **Filesystem:** read-only root filesystem, read-only `workspace/` mount, and a `tmpfs` for `/tmp`.
- **Privileges:** non-root user, all capabilities dropped, `no-new-privileges`, a pids limit, and memory and CPU limits.
- **Per run:**
  - Copies the execution's workspace (regular files only, no symlinks) into a fresh temp directory.
  - Runs the one fixed command with an empty environment.
  - Applies rlimits on CPU, memory, file size, open files and processes.
  - Enforces a wall-clock timeout that kills the whole process group.
  - Runs at most 2 jobs at a time.

Tests can't modify the real workspace. Runner tests: `docker compose exec runner python -m pytest -q -p no:cacheprovider /app/test_runner.py`.

### Permission matrix

| Agent | `write_file` | `read_file` / `list_files` / `search_files` | `run_tests` |
| --- | --- | --- | --- |
| Researcher | – | – | – |
| Analyst | – | – | – |
| Developer | **anywhere in the workspace** | yes | – |
| QA | **only under `tests/`** | yes | **yes** |
| Reviewer | – | yes | – |

Write scopes (`AGENT_WRITE_SCOPE`) are checked by the tool on every call: a QA write outside `tests/` fails with `path_not_permitted`.

Enforced by the application, not by the prompt. Agents without tools get no tool definitions, and if the model asks for a tool anyway, the task fails with `invalid_agent_response`. A tool that is registered but not allowlisted is rejected with `tool_not_permitted`.

### Workspace isolation

Each execution writes only under `workspace/<execution_id>/`. In Docker that's `/app/workspace/<execution_id>/`, which is `./workspace/` on the host. The directory is created on the first write. The `workspace/` contents are git-ignored.

- Paths must be relative, `/`-separated and non-empty. Absolute paths, `~`, `..`, `.` and empty components, backslashes, colons, control and wildcard characters are rejected. Paths are limited to 255 characters and 10 levels.
- Before writing, the target is resolved and must still be inside the execution directory. No existing path component may be a symlink, and the file is opened with `O_NOFOLLOW`, so symlinks can't redirect a write outside.
- Limits: **1 MB per file** and **50 files per execution**. Overwriting an existing file doesn't count as a new file.
- Results and errors name only the relative path, never a host path. Recorded arguments keep the path and a size + SHA-256 fingerprint of the content, not the content itself.

### Tool execution lifecycle

1. The engine creates a `ToolSession` for a task if its agent type has allowlisted tools **and** the provider supports tool calling. Otherwise the agent runs text-only, and `tools_note` on the task says why.
2. The agent sends the task plus the tool definitions. The system prompt names the tools and the rules.
3. If the model answers with tool calls, each one is run **sequentially**:
   - unknown tool: `rejected` (`unknown_tool`);
   - not allowlisted: `rejected` (`tool_not_permitted`);
   - invalid arguments: `rejected` (`invalid_arguments`), before running;
   - the tool refuses or fails: `failed`, with the tool's code (for example `path_traversal`, `file_too_large`, `too_many_files`);
   - otherwise: `succeeded`, with result metadata.
4. Every result, success or failure, goes back to the model as a tool result (`is_error` on failures). Failures are never reported as success.
5. The loop continues until the model replies without tool calls. Its final JSON answer is parsed as before.
6. **Limits:** at most **5 tool calls per task**. A turn that would exceed the limit isn't run, and the task fails with `tool_call_limit_exceeded`. The task timeout covers the whole loop.

### Execution records

Each task now also has:
- `tools_available`: the tools offered to the agent;
- `tools_note`: why allowlisted tools weren't offered, if they weren't;
- `tool_calls`: one record per requested call, with `id`, `tool`, `permission`, `arguments` (redacted), `status` (`succeeded`, `failed` or `rejected`), `result`, `error {code, message}`, `started_at`, `finished_at` and `duration_ms`.

`tool_calls` is updated live, and the records are kept even when the task later fails or times out. Task `usage` sums every model turn, including turns before a failure.

The `report` has a section **"Actions performed by tools (confirmed by tool results)"**, built only from `succeeded` records, then **"Tool calls that did NOT take effect"**. It ends by saying that everything else is model-generated text: suggestions, not executed actions. A model saying "I created X" without a successful tool record does not appear as an action.

Example: the developer task from a controlled run with a scripted tool-calling model:

```
Actions performed by tools (confirmed by tool results):
- t2 (developer) write_file: created app/main.py (124 bytes)
- t2 (developer) write_file: created README.md (38 bytes)

Tool calls that did NOT take effect:
- t2 (developer) write_file: failed (path_traversal)
```

### Providers

| Provider | Tool calling |
| --- | --- |
| `anthropic` | Native tool use (see [How requests are mapped](#how-requests-are-mapped)) |
| `mock`, `openai`, `ollama` | Not supported. A request carrying tools or tool messages returns `provider_capability_unsupported` (400); tools are never silently dropped. During execution the engine doesn't offer tools to these providers, so the developer runs text-only and `tools_note` says so. |

To use tools for real, set `ANTHROPIC_API_KEY` (see [Setup](#setup)) and run `/execute` with `"provider": "anthropic"` and a Claude model. Each tool turn is another paid model call.

### Execution lifecycle

1. **Plan.** The existing orchestrator plans, including self-repair. Planning errors return the same errors as `/plan`, and no execution is recorded.
2. **Register.** An `Execution` with a new `execution_id` goes into the in-memory registry.
3. **Schedule.** A task starts only when **all** of its dependencies have `completed`. Ready tasks start in plan order, up to `max_concurrency` at once, using asyncio. Each task is started exactly once, and an execution can't be run twice (`execution_already_started`, 409).
4. **Run.** The agent makes one gateway call per task, plus one per tool turn. Each task records `started_at`, `finished_at`, `duration_ms`, `usage`, `summary`, `output`, `error` and its tool calls.
5. **Propagate failures.** When a task fails, every task that depends on it, directly or transitively, becomes `skipped` without making a model call. Independent branches keep running.
6. **Finish.** The execution `status` is:
   - `completed` if every task completed;
   - `completed_with_errors` if some completed and some failed or were skipped;
   - `failed` if none completed.

   `usage` is the total of planning plus all agent calls. `report` is a deterministic consolidated summary with no extra model call: one line per task, then the full output of each completed task that nothing else depends on (usually the reviewer).

Task states are `pending`, `running`, `completed`, `failed` and `skipped`.

### Failure behavior

A failure is never turned into a success. A failed task carries `error: {code, message}`:

| `error.code` | Cause |
| --- | --- |
| `provider_*` (for example `provider_timeout`, `provider_rate_limited`, `provider_not_configured`) | Model Gateway error during the agent call, normalized as everywhere else |
| `invalid_agent_response` | The model's answer wasn't a JSON object with a valid `status`, `summary` and `output` |
| `agent_reported_failure` | The agent answered `"status": "failed"`. Its explanation is kept in `output`. |
| `task_timeout` | The task exceeded `ORCHESTRATOR_TASK_TIMEOUT_SECONDS` (default 300) |
| `tool_call_limit_exceeded` | The model requested more than 5 tool calls. Calls already run stay recorded. |
| `agent_not_available` | No agent is registered for that `agent_type` |
| `internal_error` | Unexpected exception. It's logged server-side and its details aren't exposed. |
| `dependency_failed` | Set on `skipped` tasks. The message names the dependency that failed or was skipped. |

`/execute` returns **200 whenever execution ran**, even if tasks failed: check `status` and `counts`. Agent calls aren't repaired or retried in this version.

### Concurrency

| Setting | Default | Range |
| --- | --- | --- |
| `max_concurrency` in the request body | `ORCHESTRATOR_MAX_CONCURRENCY` | 1-10 |
| `ORCHESTRATOR_MAX_CONCURRENCY` (env) | 3 | 1-10; invalid values fall back to 3 |
| `ORCHESTRATOR_TASK_TIMEOUT_SECONDS` (env) | 300 | 1-3600 |

Set the environment variables in `./.env` and run `docker compose up -d api`. Higher concurrency means more simultaneous model calls, which uses up provider rate limits faster.

### API

`POST /api/v1/orchestrator/execute` takes the `/plan` body plus an optional `max_concurrency`. It runs **synchronously** and returns the final execution:

```sh
curl -X POST http://localhost:8000/api/v1/orchestrator/execute \
  -H 'Content-Type: application/json' \
  -d '{
        "objective": "Design and implement a simple task management REST API",
        "provider": "mock",
        "model": "mock-model"
      }'
```

Real response with `mock` (3 of the 5 tasks omitted; `mock` returns each agent's example output):

```json
{
  "execution_id": "9c9a9c2d74c844afbdcb7617b51eed57",
  "status": "completed",
  "objective": "Design and implement a simple task management REST API",
  "summary": "Clarify requirements, design and build the solution, then test and review it.",
  "provider": "mock",
  "model": "mock-model",
  "max_concurrency": 3,
  "created_at": "2026-11-21T03:07:04.390378Z",
  "started_at": "2026-11-21T03:07:04.390422Z",
  "finished_at": "2026-11-21T03:07:04.412463Z",
  "duration_ms": 22.04,
  "planning": {"attempts": 1, "repair_attempted": false, "repair_succeeded": null,
               "usage": {"input_tokens": 275, "output_tokens": 135}},
  "tasks": [
    {"id": "t1", "title": "Gather requirements", "description": "Research the domain and list functional and non-functional requirements.",
     "agent_type": "researcher", "dependencies": [], "status": "completed",
     "started_at": "2026-11-21T03:07:04.390453Z", "finished_at": "2026-11-21T03:07:04.411552Z", "duration_ms": 21.1,
     "summary": "Researcher result for the assigned task.", "output": "Example researcher output: the full result goes here.",
     "error": null, "usage": {"input_tokens": 298, "output_tokens": 20}, "model": "mock-model",
     "tools_available": [], "tools_note": null, "tool_calls": []},
    {"id": "t5", "title": "Final review", "agent_type": "reviewer", "dependencies": ["t3", "t4"], "status": "completed", "...": "..."}
  ],
  "counts": {"total": 5, "pending": 0, "running": 0, "completed": 5, "failed": 0, "skipped": 0},
  "usage": {"input_tokens": 1920, "output_tokens": 235},
  "report": "Objective: Design and implement a simple task management REST API\nStatus: completed. 5 of 5 tasks completed, 0 failed, 0 skipped.\n..."
}
```

With a failure, the response has `"status": "completed_with_errors"`, the failed task has, for example, `"error": {"code": "provider_timeout", "message": "..."}`, and its dependents are `"skipped"` with `"error": {"code": "dependency_failed", "message": "Skipped: dependency 't2' failed."}`.

`GET /api/v1/orchestrator/executions/{execution_id}` returns the same object, live while it runs: task states, `counts` and `usage` update as tasks finish. An unknown id returns 404 `execution_not_found`.

`GET /api/v1/orchestrator/executions/{execution_id}/files` lists the files agents wrote in that execution's workspace. It returns relative paths and safe metadata only, never contents or host paths:

```json
{"execution_id": "03274186474144fe8b65347070b86005",
 "files": [{"path": "README.md", "size_bytes": 38, "modified_at": "2026-11-21T03:33:44.005356Z"},
           {"path": "app/main.py", "size_bytes": 124, "modified_at": "2026-11-21T03:33:43.950611Z"}],
 "total_files": 2, "total_bytes": 162}
```

The id must be 32 hex characters, or the response is 404 before the filesystem is touched. An execution that wrote nothing returns an empty list. Files are on disk, so they stay listable after an API restart, even though the execution record itself is gone.

To plan with Claude, send `"provider": "anthropic"` and a Claude model. Each task is one more paid model call on top of planning.

### Current limitations

- **Not tested against live APIs here.** No Anthropic or OpenAI key was available when this was built, so those providers and their tool loops are tested with mocked HTTP only. The end-to-end UI and API workflow was verified with `mock`, which writes no files. To see real file generation, add a key.
- **Tools need Anthropic or OpenAI.** With `mock` and `ollama` every agent is text-only.
- **Single API process.** Background executions run inside the API process, so they are not resumed after a restart (they are marked `interrupted`), and the API can't be scaled to several replicas as-is.
- **Plan drafts** live in memory for 1 hour; a restart discards unapproved drafts.
- **`run_tests` is Python/pytest only**, with only the runner image's packages (pytest and the standard library). No dependency installation.
- Workspaces are never cleaned up automatically, and their limits are per execution, not global.
- One gateway call per task, with no repair or retry for agent answers. Rate limits or overloads fail the task.
- With `mock`, every agent returns its fixed example output, which is useful for exercising the pipeline only.

## Tests

Tests live in `apps/api/tests/`. The API image installs `requirements-dev.txt`, so pytest is available in the container. Tests never touch `storage/aoc.db` (they use a temp database) and never call real provider APIs.

```sh
docker compose exec api python -m pytest                      # all API tests
docker compose exec api python -m pytest tests/test_api.py -k unknown   # a subset
docker compose exec runner python -m pytest -q -p no:cacheprovider /app/test_runner.py   # sandbox
```

Outside Docker, run from `apps/api` with the repo root on the path: `PYTHONPATH=../.. python -m pytest`.

Frontend checks: `docker compose exec web pnpm lint` and `docker compose exec web pnpm build`.
