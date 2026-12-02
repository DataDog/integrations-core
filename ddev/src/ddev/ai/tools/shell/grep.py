# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
import sys
from fnmatch import fnmatch
from functools import cache, partial
from pathlib import Path
from shutil import which
from typing import Annotated

from pydantic import Field

from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.core.types import ToolResult
from ddev.ai.tools.fs.file_access_policy import FileAccessError, FileAccessPolicy, canonicalize_path

from .base import CmdTool, run_command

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
)
RUN_DIR = ".ddev/ai-runs"
GREP_FLAGS = ("-n", "-E", "-I", "--no-messages")


@cache
def _ripgrep_path() -> str | None:
    return which("rg")


def _is_excluded_directory(path: Path) -> bool:
    return any(part in EXCLUDED_DIRS for part in path.parts) or any(
        parent.as_posix().endswith(f"/{RUN_DIR}") for parent in (path, *path.parents)
    )


class GrepInput(BaseToolInput):
    pattern: Annotated[str, Field(description="Regex pattern to search for")]
    path: Annotated[str, Field(description="File or directory to search in")]
    recursive: Annotated[bool, Field(description="Search recursively in directories (default: true)")] = True


class GrepTool(CmdTool[GrepInput]):
    """Searches for a regex pattern in files. Returns matching lines with file path and line
    numbers. Use to find specific config values, ports, hostnames across files. Supports extended
    regex syntax. Output might be truncated for large results.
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
        # Prune directory walks, but allow an explicit file (for example, an
        # HTTP response saved under .ddev/ai-runs) through the normal policy.
        if _is_excluded_directory(search_path) and search_path.is_dir():
            return ToolResult(success=True, data="(no output)")

        stdout_filter = None
        if tool_input.recursive:
            stdout_filter = partial(self._filter_stdout, basename_excludes=self._basename_excludes(search_path))
        walk_with_find = tool_input.recursive and _ripgrep_path() is None
        env = None
        if walk_with_find and sys.platform == "win32":
            # Git for Windows (MSYS2) can expand wildcard arguments from native
            # Python before find sees them. Let find interpret its own patterns.
            env = os.environ.copy()
            for setting in ("MSYS", "CYGWIN"):
                env[setting] = f"{env.get(setting, '')} noglob".strip()
        result = await run_command(
            self.cmd(tool_input),
            timeout=self.timeout,
            stdout_filter=stdout_filter,
            env=env,
            kill_process_group=walk_with_find,
        )
        # Both backends exit nonzero when no lines match — not a failure.
        if not result.success and result.error is None:
            return result.model_copy(update={"success": True})
        return result

    def cmd(self, tool_input: GrepInput) -> list[str]:
        pattern, path = tool_input.pattern, tool_input.path
        if rg := _ripgrep_path():
            cmd = [rg, "-n", "--hidden", "--no-ignore", "--no-config", "--no-messages"]
            if tool_input.recursive:
                cmd.extend(("--with-filename", "--null"))
                for directory in EXCLUDED_DIRS:
                    cmd.extend(("--glob", f"!{directory}/"))
                cmd.extend(("--glob", f"!**/{RUN_DIR}/"))
            else:
                cmd.extend(("--no-filename", "--maxdepth", "0"))
            return [*cmd, "--", pattern, path]
        if not tool_input.recursive:
            return ["grep", *GREP_FLAGS, "--", pattern, path]

        return self._find_grep_cmd(pattern, path)

    def _find_grep_cmd(self, pattern: str, path: str) -> list[str]:
        # GNU grep's --exclude-dir matches basenames when recursing, so it cannot
        # prune .ddev/ai-runs without also skipping other ai-runs directories.
        # Pass the regex outside -exec: find interprets {} and ; in its arguments.
        if path.startswith(("-", "!", "(")):
            path = f"./{path}"
        cmd = ["env", f"DDEV_GREP_PATTERN={pattern}", "find", "-H", path, "-type", "d", "("]
        for directory in EXCLUDED_DIRS:
            cmd.extend(("-name", directory, "-o"))
        cmd.extend(("-path", RUN_DIR, "-o", "-path", f"*/{RUN_DIR}", ")", "-prune", "-o", "-type", "f"))
        for pat in self._basename_excludes(canonicalize_path(path)):
            cmd.extend(("!", "-name", pat))
        cmd.extend(
            (
                "-exec",
                "sh",
                "-c",
                'exec grep -e "$DDEV_GREP_PATTERN" "$@"',
                "grep",
                *GREP_FLAGS,
                "--with-filename",
                "--null",
                "--",
                "{}",
                "+",
            )
        )
        return cmd

    def _basename_excludes(self, search_path: Path) -> tuple[str, ...]:
        # An overlapping search may include these names inside the write root,
        # where the policy allows them. Let the per-file check decide instead.
        write_root = self._policy.write_root
        if search_path.is_relative_to(write_root) or write_root.is_relative_to(search_path):
            return ()
        return self._policy.basename_patterns

    def _filter_stdout(self, stdout: str, *, basename_excludes: tuple[str, ...] = ()) -> str:
        """Filter recursive output in the shared <filename> NUL <lineno>:<content> format."""
        decision: dict[str, bool] = {}
        result: list[str] = []
        emitted_denials: set[str] = set()
        start = 0
        # The filename can contain a newline; only look for the end of a line
        # after consuming the NUL-terminated filename.
        while (nul := stdout.find("\0", start)) != -1:
            end = stdout.find("\n", nul + 1)
            if end == -1:
                end = len(stdout)
            filename, rest = stdout[start:nul], stdout[nul + 1 : end].removesuffix("\r")
            start = end + 1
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
