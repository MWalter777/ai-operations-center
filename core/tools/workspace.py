"""Per-execution workspace sandbox and the write-only workspace file tool.

Every execution gets ``<root>/<execution_id>/``. All writes are confined to
that directory:

- paths must be relative, non-empty, use ``/`` separators and contain no
  ``..``, ``.``, empty or control-character components;
- no existing component of the path may be a symlink, and the final file is
  opened with ``O_NOFOLLOW``; the resolved target must still be inside the
  execution directory;
- files are capped at ``MAX_FILE_BYTES`` and executions at ``MAX_FILES``.

Reads go through the same validation and also refuse symlinks. Nothing here
deletes files, executes anything, or returns host paths.
"""

import hashlib
import os
import re
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, Field

from .base import Tool, ToolContext, ToolError, ToolInput

MAX_FILE_BYTES = 1_000_000  # 1 MB
MAX_FILES = 50  # per execution
MAX_PATH_CHARS = 255
MAX_PATH_DEPTH = 10
MAX_READ_CHARS = 100_000  # read_file returns at most this much text to the model
MAX_SEARCH_RESULTS = 50
MAX_SEARCH_LINE_CHARS = 300

_EXECUTION_ID = re.compile(r"^[0-9a-f]{32}$")
_FORBIDDEN_CHARS = re.compile(r"[\x00-\x1f\x7f\\:*?\"<>|]")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def default_workspace_root() -> Path:
    """``<repo>/workspace``. In the API container this is ``/app/workspace``
    (``core/`` is mounted at ``/app/core``), which compose maps to ./workspace."""
    return Path(__file__).resolve().parents[2] / "workspace"


def is_valid_execution_id(execution_id: str) -> bool:
    return bool(_EXECUTION_ID.fullmatch(execution_id))


class WorkspaceFile(BaseModel):
    path: str = Field(description="Path relative to the execution workspace.")
    size_bytes: int
    modified_at: datetime


class Workspace:
    """Confined view of one execution's directory. The directory is created
    lazily on the first write, so executions that write nothing leave no trace."""

    def __init__(
        self,
        root: Path,
        execution_id: str,
        *,
        max_file_bytes: int = MAX_FILE_BYTES,
        max_files: int = MAX_FILES,
    ) -> None:
        if not is_valid_execution_id(execution_id):
            raise ValueError("execution_id must be 32 lowercase hex characters")
        self.execution_id = execution_id
        self._base = Path(root).resolve()
        self.directory = self._base / execution_id
        self.max_file_bytes = max_file_bytes
        self.max_files = max_files

    # --- path validation -----------------------------------------------------

    @staticmethod
    def normalize(path: str) -> PurePosixPath:
        """Validate a model-supplied relative path. Raises ToolError."""
        if not isinstance(path, str) or not path.strip():
            raise ToolError("invalid_path", "The path must not be empty.")
        if len(path) > MAX_PATH_CHARS:
            raise ToolError("invalid_path", f"The path is longer than {MAX_PATH_CHARS} characters.")
        if _FORBIDDEN_CHARS.search(path):
            raise ToolError(
                "invalid_path",
                "The path contains a forbidden character (backslash, colon, control or wildcard "
                "characters). Use '/' separated relative paths.",
            )
        if path.startswith("/") or path.startswith("~"):
            raise ToolError("absolute_path", "Absolute paths are not allowed; use a path relative to the workspace.")
        parts = path.split("/")
        if any(p == ".." for p in parts):
            raise ToolError("path_traversal", "'..' is not allowed in workspace paths.")
        if any(p in ("", ".") for p in parts):
            raise ToolError("invalid_path", "The path has empty or '.' components.")
        if len(parts) > MAX_PATH_DEPTH:
            raise ToolError("invalid_path", f"The path is nested deeper than {MAX_PATH_DEPTH} levels.")
        return PurePosixPath(*parts)

    def _check_no_symlinks(self, relative: PurePosixPath) -> None:
        """No existing component (workspace dir included) may be a symlink."""
        current = self.directory
        for component in (None, *relative.parts):
            if component is not None:
                current = current / component
            try:
                mode = os.lstat(current).st_mode
            except FileNotFoundError:
                return  # the rest does not exist yet
            if stat.S_ISLNK(mode):
                raise ToolError("path_outside_workspace", "The path goes through a symbolic link.")

    def _inside(self, target: Path) -> bool:
        try:
            target.resolve().relative_to(self.directory.resolve())
        except ValueError:
            return False
        return True

    # --- operations --------------------------------------------------------------

    def write_text(self, path: str, content: str) -> dict[str, Any]:
        """Create or overwrite one file. Synchronous on purpose: with no await
        between the checks and the write, concurrent tasks on the same event
        loop cannot interleave inside it."""
        relative = self.normalize(path)
        data = content.encode("utf-8")
        if len(data) > self.max_file_bytes:
            raise ToolError(
                "file_too_large",
                f"The content is {len(data)} bytes; the limit is {self.max_file_bytes} bytes per file.",
            )

        self._check_no_symlinks(relative)
        target = self.directory / relative
        if not self._inside(target):
            raise ToolError("path_outside_workspace", "The path resolves outside the execution workspace.")

        try:
            existing = os.lstat(target)
        except FileNotFoundError:
            existing = None
        if existing is not None and not stat.S_ISREG(existing.st_mode):
            raise ToolError("not_a_file", f"'{relative}' exists and is not a regular file.")
        if existing is None and self.file_count() >= self.max_files:
            raise ToolError(
                "too_many_files", f"This execution already has the maximum of {self.max_files} files."
            )

        # Create parents one level at a time, re-checking for symlinks.
        current = self.directory
        for component in (None, *relative.parent.parts):
            if component is not None:
                current = current / component
            try:
                current.mkdir(mode=0o755)
            except FileExistsError:
                pass
            if os.path.islink(current) or not current.is_dir():
                raise ToolError("path_outside_workspace", "A parent of the path is not a plain directory.")
        if not self._inside(target):
            raise ToolError("path_outside_workspace", "The path resolves outside the execution workspace.")

        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_NOFOLLOW
        try:
            fd = os.open(target, flags, 0o644)
        except OSError as exc:
            # Message names only the relative path, never the host location.
            raise ToolError("write_failed", f"Could not write '{relative}' ({type(exc).__name__}).") from exc
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)

        return {
            "operation": "overwritten" if existing is not None else "created",
            "path": str(relative),
            "bytes_written": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    def _existing_file(self, path: str) -> tuple[PurePosixPath, Path]:
        relative = self.normalize(path)
        self._check_no_symlinks(relative)
        target = self.directory / relative
        if not self._inside(target):
            raise ToolError("path_outside_workspace", "The path resolves outside the execution workspace.")
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            raise ToolError("file_not_found", f"'{relative}' does not exist in the workspace.") from None
        if not stat.S_ISREG(info.st_mode):
            raise ToolError("not_a_file", f"'{relative}' is not a regular file.")
        return relative, target

    def read_bytes(self, path: str) -> tuple[str, bytes]:
        """Validated read of one workspace file (no symlinks, size-capped)."""
        relative, target = self._existing_file(path)
        try:
            fd = os.open(target, os.O_RDONLY | _O_NOFOLLOW)
        except OSError as exc:
            raise ToolError("read_failed", f"Could not read '{relative}' ({type(exc).__name__}).") from exc
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(self.max_file_bytes + 1)
        if len(data) > self.max_file_bytes:
            raise ToolError("file_too_large", f"'{relative}' is larger than {self.max_file_bytes} bytes.")
        return str(relative), data

    def read_text(self, path: str, max_chars: int = MAX_READ_CHARS) -> dict[str, Any]:
        relative, data = self.read_bytes(path)
        text = _decode_text(data)
        if text is None:
            raise ToolError("binary_file", f"'{relative}' is not a UTF-8 text file.")
        return {
            "path": relative,
            "size_bytes": len(data),
            "content": text[:max_chars],
            "truncated": len(text) > max_chars,
        }

    def search(self, query: str, *, case_sensitive: bool = False, max_results: int = MAX_SEARCH_RESULTS) -> dict[str, Any]:
        """Literal (non-regex) search over the workspace's text files."""
        if not query:
            raise ToolError("invalid_arguments", "The query must not be empty.")
        needle = query if case_sensitive else query.lower()
        matches: list[dict[str, Any]] = []
        files_searched = 0
        truncated = False
        for entry in self.list_files():
            try:
                _, data = self.read_bytes(entry.path)
            except ToolError:
                continue
            text = _decode_text(data)
            if text is None:
                continue
            files_searched += 1
            for number, line in enumerate(text.splitlines(), start=1):
                haystack = line if case_sensitive else line.lower()
                if needle in haystack:
                    if len(matches) >= max_results:
                        truncated = True
                        break
                    matches.append({"path": entry.path, "line": number, "text": line.strip()[:MAX_SEARCH_LINE_CHARS]})
            if truncated:
                break
        return {"query": query, "matches": matches, "files_searched": files_searched, "truncated": truncated}

    def list_files(self) -> list[WorkspaceFile]:
        """Regular files only, relative paths only; symlinks are ignored."""
        if not self.directory.is_dir() or self.directory.is_symlink():
            return []
        files: list[WorkspaceFile] = []
        for dirpath, dirnames, filenames in os.walk(self.directory, followlinks=False):
            dirnames.sort()
            for name in sorted(filenames):
                full = Path(dirpath) / name
                info = os.lstat(full)
                if not stat.S_ISREG(info.st_mode):
                    continue
                files.append(
                    WorkspaceFile(
                        path=full.relative_to(self.directory).as_posix(),
                        size_bytes=info.st_size,
                        modified_at=datetime.fromtimestamp(info.st_mtime, timezone.utc),
                    )
                )
        return files

    def file_count(self) -> int:
        return len(self.list_files())

    # --- deletion (API only; agents have no delete tool) --------------------------------

    def delete_file(self, path: str) -> str:
        """Delete one regular file (validated like a read) and any directories it
        leaves empty. Returns the normalized relative path."""
        relative, target = self._existing_file(path)
        target.unlink()
        parent = target.parent
        while parent != self.directory and self._inside(parent):
            try:
                parent.rmdir()  # only succeeds when empty
            except OSError:
                break
            parent = parent.parent
        return relative.as_posix()

    def delete_all(self) -> None:
        """Remove the whole workspace directory. A symlinked directory is only
        unlinked, never followed; rmtree does not follow links inside."""
        if self.directory.is_symlink():
            self.directory.unlink()
        elif self.directory.exists():
            shutil.rmtree(self.directory)


def _decode_text(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


class WriteFileInput(ToolInput):
    path: str = Field(
        min_length=1,
        max_length=MAX_PATH_CHARS,
        description="File path relative to the execution workspace, '/' separated, e.g. 'src/app.py'.",
    )
    content: str = Field(description="Complete UTF-8 file content. Replaces the file if it exists.")


class WriteFileTool(Tool):
    name = "write_file"
    description = (
        "Create or overwrite one UTF-8 text file inside this execution's private workspace. "
        "Parent directories are created automatically. Paths are relative to the workspace "
        f"(no absolute paths, no '..'). Limits: {MAX_FILE_BYTES} bytes per file, {MAX_FILES} "
        "files per execution. The tool cannot read, delete, list or run files. The result "
        "reports whether the file was created or overwritten."
    )
    permission = "workspace:write"
    input_model = WriteFileInput

    def redact(self, arguments: WriteFileInput) -> dict[str, Any]:
        # The full content is already in the file; history keeps a fingerprint.
        data = arguments.content.encode("utf-8")
        return {
            "path": arguments.path,
            "content": f"<{len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()[:16]}>",
        }

    def run(self, arguments: WriteFileInput, context: ToolContext) -> dict[str, Any]:
        scope = context.write_scope
        if scope is None:
            raise ToolError("tool_not_permitted", "This agent may not write files.")
        if scope:
            normalized = str(Workspace.normalize(arguments.path))
            if not normalized.startswith(scope):
                raise ToolError(
                    "path_not_permitted",
                    f"The {context.agent_type} agent may only write files under '{scope}'.",
                )
        return context.workspace.write_text(arguments.path, arguments.content)


class ReadFileInput(ToolInput):
    path: str = Field(min_length=1, max_length=MAX_PATH_CHARS, description="File path relative to the workspace.")


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read one UTF-8 text file from this execution's workspace. Returns its content "
        f"(first {MAX_READ_CHARS} characters) and size. Cannot read anything outside the workspace."
    )
    permission = "workspace:read"
    input_model = ReadFileInput

    def run(self, arguments: ReadFileInput, context: ToolContext) -> dict[str, Any]:
        return context.workspace.read_text(arguments.path)

    def record_result(self, result: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in result.items() if k != "content"} | {"chars_returned": len(result.get("content", ""))}


class ListFilesInput(ToolInput):
    pass


class ListFilesTool(Tool):
    name = "list_files"
    description = "List every file in this execution's workspace with its size in bytes."
    permission = "workspace:read"
    input_model = ListFilesInput

    def run(self, arguments: ListFilesInput, context: ToolContext) -> dict[str, Any]:
        files = context.workspace.list_files()
        return {
            "files": [{"path": f.path, "size_bytes": f.size_bytes} for f in files],
            "total_files": len(files),
        }


class SearchFilesInput(ToolInput):
    query: str = Field(min_length=1, max_length=200, description="Literal text to find (not a regex).")
    case_sensitive: bool = False


class SearchFilesTool(Tool):
    name = "search_files"
    description = (
        "Search the text files in this execution's workspace for a literal string. Returns up to "
        f"{MAX_SEARCH_RESULTS} matching lines with path and line number."
    )
    permission = "workspace:read"
    input_model = SearchFilesInput

    def run(self, arguments: SearchFilesInput, context: ToolContext) -> dict[str, Any]:
        return context.workspace.search(arguments.query, case_sensitive=arguments.case_sensitive)

    def record_result(self, result: dict[str, Any]) -> dict[str, Any]:
        matches = result.get("matches", [])
        return {
            "query": result.get("query"),
            "match_count": len(matches),
            "files_matched": sorted({m["path"] for m in matches}),
            "files_searched": result.get("files_searched"),
            "truncated": result.get("truncated"),
        }
