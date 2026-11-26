# Setup prompt

Paste everything below the line into an AI coding assistant with terminal access (for example Claude Code), opened in the project folder or in the folder where you want the project. It sets up and starts AI Operations Center on this computer, following `README.md` → *Quick start (step by step)*.

---

Set up and run the **AI Operations Center** project on this computer. It runs entirely in Docker Compose: a FastAPI API, a React web app, a sandboxed pytest runner, and Ollama with local models. The full guide is in `README.md`, section "Quick start (step by step)". Follow it, and use these rules.

**Rules**

- Ask me before installing or updating any software, and before anything that needs administrator rights or a restart. Tell me exactly what you'll install and from where (use the official sources in the README: winget, Homebrew, get.docker.com).
- Never print, log or commit API keys. Keys go only in the local `.env` file, which is git-ignored. If I want to add a key, tell me which line to fill in, and I'll type it myself.
- Don't commit, push, or change project code. Configuration files (`.env`) are fine.
- Before running a command, say in one line what it does. If a step fails, show me the relevant error lines and the fix you propose, then continue.

**Steps**

1. **Detect the system**: OS and version, CPU architecture, free disk space (need about 25 GB), RAM (16 GB recommended), and whether an NVIDIA GPU is present (`nvidia-smi`).
2. **Check prerequisites**: `git --version` (≥ 2.40), `docker --version` (≥ 25), `docker compose version` (≥ v2.20), and that the Docker engine is running (`docker info`). On Windows, Docker Desktop must use the WSL 2 backend. If something is missing or too old, propose the install from README step 2 and wait for my OK. After installing Docker, I may need to restart and open Docker Desktop; tell me, then re-check.
3. **Get the code**: if the current folder is not the project (no `docker-compose.yml`), ask me for the repository URL and `git clone` it, then work inside it.
4. **Configure** (README step 3):
   - If `.env` doesn't exist, copy it from `.env.example`.
   - GPU lines: enable `COMPOSE_PATH_SEPARATOR=:` and `COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml` only if `nvidia-smi` works. On Linux, also check the NVIDIA Container Toolkit with `docker run --rm --gpus all ubuntu nvidia-smi`. Otherwise keep them commented.
   - Models: if RAM is under 12 GB or free disk under 12 GB, set `OLLAMA_MODELS=llama3.2:3b`. Otherwise leave the default (`llama3.2:3b dolphin3 huihui_ai/dolphin3-abliterated:8b hf.co/bartowski/L3-8B-Stheno-v3.2-GGUF:Q4_K_M`).
   - Ask whether I want to add an Anthropic or OpenAI API key now. They're optional.
5. **Start**: `docker compose up --build -d`, then wait until `docker compose ps` shows `api`, `runner`, `ollama` and `web` as healthy. Check about every 15 s, for up to 10 minutes on the first build. If one is unhealthy, read its logs (`docker compose logs --tail 80 <service>`) and fix the cause.
6. **Models**: follow `docker compose logs -f ollama-pull` until it prints `== models ready`, or report its progress if it's slow. Then confirm with `docker compose exec ollama ollama list`.
7. **Verify**:
   - `curl http://localhost:8000/health`.
   - `curl http://localhost:5173/api/v1/models/providers`: Ollama must be reachable and list the models.
   - Backend tests: `docker compose exec api python -m pytest -q` (on Windows Git Bash, prefix container paths with `MSYS_NO_PATHCONV=1`).
   - A real chat: create a conversation with `POST http://localhost:5173/api/v1/chat/conversations` (`{"provider":"ollama","model":"llama3.2:3b"}`), then stream one message with `POST .../conversations/<id>/messages/stream` (`{"content":"Say hello in five words."}`). Expect `delta` events, then `done`.
8. **Report**:
   - What you installed or changed.
   - Whether the GPU is used.
   - Which models are available.
   - The test result.
   - The URLs: web app http://localhost:5173, API docs http://localhost:8000/docs.
   - The everyday commands (start, stop, logs, update) from the README.
