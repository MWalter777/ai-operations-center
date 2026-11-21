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

- Planning only: no task execution, agents, scheduling, or persistence. Plans aren't stored.
- Only one repair attempt per request. If the first output was cut off at `max_tokens`, the repair runs with the same budget and may be cut off again. Raise `max_tokens` for very large objectives.
- Gateway errors (rate limits, timeouts, overloads) aren't retried. That belongs in a future central retry policy.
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
