# AI Operations Center

Modular multi-agent platform. FastAPI backend (`apps/api`), React + TypeScript + Vite frontend (`apps/web`), shared Python modules (`core/`), all run with Docker Compose.

## Running

```sh
docker compose up -d     # API on http://localhost:8000 (docs at /docs), web on http://localhost:5173
```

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
| `openai` | Scaffold: builds the Chat Completions payload, no calls yet. | `OPENAI_API_KEY` |
| `ollama` | Scaffold: builds the `/api/chat` payload, no calls yet. | `OLLAMA_BASE_URL` (default `http://localhost:11434`) |

The OpenAI and Ollama scaffolds return **503** when their key is missing and **501** otherwise, until their HTTP calls are implemented.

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
- **Response:** the text blocks are concatenated, and thinking and other blocks are skipped. `stop_reason` maps to `finish_reason` (`end_turn` becomes `stop`, `max_tokens` becomes `length`). `usage.input_tokens` includes cached tokens, with the breakdown in `metadata`. `metadata` also carries the message `id` and the `request_id`.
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
- No tools, images, prompt caching or effort control yet. The gateway contract carries plain text messages only.
- A new HTTP connection is opened for each request.

## Orchestrator

`core/orchestrator/` turns a user's objective into a validated execution plan: an ordered set of tasks, each assigned to a specialist agent type. It only plans. **Nothing is executed yet.**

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

Plan errors are 502 because the model, not the client, produced the bad output.

### Current limitations

- Planning only: no task execution, agents, scheduling, or persistence. Plans aren't stored.
- No automatic retry or repair when the model returns an invalid plan. The error is returned to the caller.
- The mock provider returns the same example plan for every objective. It exercises the pipeline, not planning quality.
- Only `mock` and `anthropic` can produce plans. OpenAI and Ollama are still scaffolds.
- Task status has a single state, `pending`.

## Tests

Tests live in `apps/api/tests/`. Test-only dependencies are in `apps/api/requirements-dev.txt`, so the runtime container doesn't install them.

```sh
# inside the running API container
docker compose exec api pip install -r requirements-dev.txt   # once per container
docker compose exec api python -m pytest                      # all tests
docker compose exec api python -m pytest tests/test_api.py -k unknown   # a subset
```

Outside Docker, run from `apps/api` with the repo root on the path: `PYTHONPATH=../.. python -m pytest`.

Frontend checks: `docker compose exec web pnpm lint` and `docker compose exec web pnpm build`.
