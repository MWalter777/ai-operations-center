"""Context for continuing a project: what earlier runs did and what is in the workspace.

The text is handed to the planner and to every agent of the new run, always
fenced as reference data. It is bounded so a long project cannot blow up the
prompt: the latest runs only, a capped file list, and small text files inlined
up to a budget (agents with ``read_file`` can read the rest themselves).
"""

from core.tools import ToolError, Workspace

from .execution import Execution

MAX_RUNS = 6
MAX_SUMMARY_CHARS = 600
MAX_TASK_SUMMARY_CHARS = 200
MAX_LISTED_FILES = 100
CONTENT_BUDGET_CHARS = 12_000
MAX_INLINE_FILE_CHARS = 4_000


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_project_context(history: list[Execution], workspace: Workspace) -> str:
    """``history``: the project's executions, oldest first."""
    parts: list[str] = []
    shown = history[-MAX_RUNS:]
    if len(history) > len(shown):
        parts.append(f"({len(history) - len(shown)} older run(s) omitted.)")
    for number, run in enumerate(shown, start=len(history) - len(shown) + 1):
        lines = [f"Run {number} ({run.status.value}, {run.created_at:%Y-%m-%d %H:%M} UTC): {run.objective}"]
        if run.summary:
            lines.append(f"  Plan: {_clip(run.summary, MAX_SUMMARY_CHARS)}")
        for task in run.tasks:
            if task.summary or task.error:
                note = task.summary or (task.error.message if task.error else "")
                lines.append(f"  - {task.id} ({task.agent_type.value}, {task.status.value}): "
                             f"{_clip(note, MAX_TASK_SUMMARY_CHARS)}")
        if run.error:
            lines.append(f"  Stopped: {run.error.code}: {_clip(run.error.message, MAX_TASK_SUMMARY_CHARS)}")
        parts.append("\n".join(lines))

    files = workspace.list_files()
    if not files:
        parts.append("Workspace files: none yet.")
        return "\n\n".join(parts)

    listed = files[:MAX_LISTED_FILES]
    file_lines = [f"- {f.path} ({f.size_bytes} bytes)" for f in listed]
    if len(files) > len(listed):
        file_lines.append(f"- … and {len(files) - len(listed)} more")
    parts.append(f"Workspace files ({len(files)}):\n" + "\n".join(file_lines))

    budget = CONTENT_BUDGET_CHARS
    inlined: list[str] = []
    for f in sorted(listed, key=lambda f: f.size_bytes):
        if budget <= 0 or f.size_bytes > MAX_INLINE_FILE_CHARS * 4:
            continue
        try:
            text = workspace.read_text(f.path)["content"]
        except ToolError:
            continue  # binary, vanished, too large: listed above anyway
        if len(text) > MAX_INLINE_FILE_CHARS or len(text) > budget:
            continue
        budget -= len(text)
        inlined.append(f"--- {f.path} ---\n{text}")
    if inlined:
        parts.append("Contents of small files:\n" + "\n\n".join(inlined))
    return "\n\n".join(parts)
