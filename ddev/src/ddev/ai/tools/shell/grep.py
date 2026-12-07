# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
from base64 import b64decode
from collections.abc import Iterable, Iterator
from contextlib import suppress
from fnmatch import fnmatch
from functools import cache, partial
from pathlib import Path
from shutil import which
from typing import Annotated

from pydantic import Field

from ddev.ai.constants import TOGO_EXECUTIONS_DIR
from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.core.types import ToolResult
from ddev.ai.tools.fs.file_access_policy import FileAccessError, FileAccessPolicy, canonicalize_path

from .base import CmdTool, run_command, run_command_with_status

EXCLUDED_DIRS = (
    ".git",
    ".venv",
    "venv",
    "node_modules",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "__pycache__",
    ".benchmarks",
    ".worktrees",
)
GREP_FLAGS = ("-n", "-E", "-I", "--no-messages")


@cache
def _ripgrep_path() -> str | None:
    return which("rg")


def _ripgrep_rejected_pattern(stderr: str) -> bool:
    diagnostic = stderr.removeprefix("rg: ").partition("\n")[0].removesuffix("\r")
    if diagnostic in ("regex parse error:", r'the literal "\n" is not allowed in a regex'):
        return True
    size_limit = "compiled regex exceeds size limit of "
    return diagnostic.startswith(size_limit) and diagnostic[len(size_limit) :].isdecimal()


def _is_execution_path(path: Path) -> bool:
    return any(directory.parts[-2:] == (".ddev", TOGO_EXECUTIONS_DIR) for directory in (path, *path.parents))


def _grep_matches(stdout: str) -> Iterator[tuple[str, str]]:
    start = 0
    # The filename can contain a newline. Consume the NUL before finding
    # the end of the match line.
    while (nul := stdout.find("\0", start)) != -1:
        end = stdout.find("\n", nul + 1)
        if end == -1:
            end = len(stdout)
        yield stdout[start:nul], stdout[nul + 1 : end].removesuffix("\r")
        start = end + 1


def _ripgrep_text(value: object, *, errors: str = "strict") -> str | None:
    if not isinstance(value, dict):
        return None
    if isinstance(text := value.get("text"), str):
        return text
    if isinstance(encoded := value.get("bytes"), str):
        with suppress(ValueError):
            return b64decode(encoded, validate=True).decode("utf-8", errors=errors)
    return None


def _ripgrep_matches(stdout: str) -> Iterator[tuple[str, str]]:
    pending: dict[str, list[str]] = {}
    for line in stdout.split("\n"):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or not isinstance(data := record.get("data"), dict):
            continue
        kind = record.get("type")
        if kind not in ("match", "end"):
            continue
        # Never use a lossy filename for the policy lookup.
        filename = _ripgrep_text(data.get("path"))
        if not filename or "\0" in filename:
            continue
        if kind == "end":
            matches = pending.pop(filename, ())
            # A file may emit a match before rg discovers it is binary. Only
            # release a file's matches after its end record confirms otherwise.
            if "binary_offset" in data and data["binary_offset"] is None:
                yield from ((filename, match) for match in matches)
        else:
            number = data.get("line_number")
            content = _ripgrep_text(data.get("lines"), errors="replace")
            if type(number) is int and number > 0 and content is not None:
                content = content.removesuffix("\n").removesuffix("\r")
                pending.setdefault(filename, []).append(f"{number}:{content}")


class GrepInput(BaseToolInput):
    pattern: Annotated[str, Field(description="Regex pattern to search for")]
    path: Annotated[str, Field(description="File or directory to search in")]
    recursive: Annotated[bool, Field(description="Search recursively in directories (default: true)")] = True


class GrepTool(CmdTool[GrepInput]):
    """Searches for a regex pattern in files. Returns matching lines with file path and line
    numbers. Use to find specific config values, ports, and hostnames across files. Uses ripgrep
    (Rust regex syntax) when available; otherwise or if ripgrep rejects the pattern, uses grep
    (extended regular expressions). Output might be truncated for large results.
    """

    timeout = 30

    def __init__(self, policy: FileAccessPolicy) -> None:
        self._policy = policy

    @property
    def name(self) -> str:
        return "grep"

    async def __call__(self, tool_input: GrepInput) -> ToolResult:
        try:
            search_path = self._policy.assert_readable(tool_input.path)
        except FileAccessError as e:
            return ToolResult(success=False, error=str(e))
        basename_excludes = self._basename_excludes(search_path) if tool_input.recursive else ()
        if rg := _ripgrep_path():
            rg_filter = (
                partial(self._filter_ripgrep_stdout, basename_excludes=basename_excludes)
                if tool_input.recursive
                else None
            )
            command = await run_command_with_status(
                self._ripgrep_cmd(tool_input, rg), timeout=self.timeout, stdout_filter=rg_filter
            )
            if command.returncode == 1:  # No matches.
                return command.result.model_copy(update={"success": True})
            if command.returncode != 2 or not _ripgrep_rejected_pattern(command.stderr):
                return command.result

        result = await run_command(
            self._grep_cmd(tool_input, search_path, basename_excludes),
            timeout=self.timeout,
            stdout_filter=partial(self._filter_stdout, basename_excludes=basename_excludes)
            if tool_input.recursive
            else None,
        )
        # Preserve grep's existing handling of nonzero exits without a tool error.
        if not result.success and result.error is None:
            return result.model_copy(update={"success": True})
        return result

    def cmd(self, tool_input: GrepInput) -> list[str]:
        if rg := _ripgrep_path():
            return self._ripgrep_cmd(tool_input, rg)
        search_path = canonicalize_path(tool_input.path)
        return self._grep_cmd(tool_input, search_path, self._basename_excludes(search_path))

    def _ripgrep_cmd(self, tool_input: GrepInput, rg: str) -> list[str]:
        cmd = [rg, "-n", "--hidden", "--glob", "!.git/", "--no-config", "--no-messages"]
        if tool_input.recursive:
            cmd.append("--json")
        else:
            cmd.extend(("--no-filename", "--maxdepth", "0"))
        return [*cmd, "--", tool_input.pattern, tool_input.path]

    def _grep_cmd(self, tool_input: GrepInput, search_path: Path, basename_excludes: tuple[str, ...]) -> list[str]:
        cmd = ["grep", *GREP_FLAGS]
        if tool_input.recursive:
            cmd.extend(("-r", "--with-filename", "--null"))
            cmd.extend(f"--exclude-dir={directory}" for directory in EXCLUDED_DIRS)
            # GNU grep also applies the basename exclusion to the starting path.
            if not _is_execution_path(search_path):
                cmd.append(f"--exclude-dir={TOGO_EXECUTIONS_DIR}")
            cmd.extend(f"--exclude={pattern}" for pattern in basename_excludes)
        return [*cmd, "--", tool_input.pattern, tool_input.path]

    def _basename_excludes(self, search_path: Path) -> tuple[str, ...]:
        # An overlapping search may include these names inside the write root,
        # where the policy allows them. Let the per-file check decide instead.
        write_root = self._policy.write_root
        if search_path.is_relative_to(write_root) or write_root.is_relative_to(search_path):
            return ()
        return self._policy.basename_patterns

    def _filter_stdout(self, stdout: str, *, basename_excludes: tuple[str, ...] = ()) -> str:
        return self._filter_matches(_grep_matches(stdout), basename_excludes=basename_excludes)

    def _filter_ripgrep_stdout(self, stdout: str, *, basename_excludes: tuple[str, ...] = ()) -> str:
        return self._filter_matches(_ripgrep_matches(stdout), basename_excludes=basename_excludes)

    def _filter_matches(self, matches: Iterable[tuple[str, str]], *, basename_excludes: tuple[str, ...]) -> str:
        decision: dict[str, bool] = {}
        result: list[str] = []
        emitted_denials: set[str] = set()
        for filename, rest in matches:
            allowed = decision.get(filename)
            if allowed is None:
                # Keep basename exclusions silent in both backends. Unlike find's
                # -name on files, an rg glob would also hide entire directories.
                if basename_excludes and any(fnmatch(Path(filename).name, pat) for pat in basename_excludes):
                    decision[filename] = False
                    emitted_denials.add(filename)
                    continue
                try:
                    self._policy.assert_readable(filename)
                    allowed = True
                except FileAccessError:
                    allowed = False
                decision[filename] = allowed
            if allowed:
                result.append(f"{filename}:{rest}")
            elif filename not in emitted_denials:
                result.append(f"{filename}: Read denied by policy")
                emitted_denials.add(filename)
        return "\n".join(result)
