# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import re
import shlex
from base64 import b64decode
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from fnmatch import fnmatch
from functools import cache, partial
from pathlib import Path
from shutil import which
from typing import Annotated

from pydantic import Field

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
)
RUN_DIR = ".ddev/ai-runs"
GREP_FLAGS = ("-n", "-E", "-I", "--no-messages")
RIPGREP_SHARED_TOKEN = re.compile(
    r"""
    (?P<atom>
        \\[.^$*+?{}()\[\]|\\]                              # escaped ERE metacharacter
        | \[\^?-?[A-Za-z0-9_./: ]+-?\]                    # literals, not locale-sensitive ranges
        | \.                                             # wildcard
        | (?![\\|*+?(){}\[\]^$.])[ -~]                   # printable ASCII literal
    )
    | (?P<repeat>[*+?]|\{[0-9]+(?:,[0-9]*)?\})
    | [|()^$]
    """,
    re.VERBOSE,
)
RIPGREP_REGEX_ERRORS = (
    "regex could not be compiled with either the default regex engine or with PCRE2",
    "regex parse error:",
    "PCRE2 is not available in this build of ripgrep",
)


@cache
def _ripgrep_path() -> str | None:
    return which("rg")


def _uses_shared_regex_syntax(pattern: str) -> bool:
    # The engines can accept the same pattern but match different lines. Only
    # opt into rg for a conservative subset of their shared regex syntax.
    pos = depth = 0
    can_repeat = False
    while pos < len(pattern):
        token = RIPGREP_SHARED_TOKEN.match(pattern, pos)
        if token is None or (token.lastgroup == "repeat" and not can_repeat):
            return False
        operator = token[0]
        if operator == "(":
            depth += 1
        elif operator == ")":
            if depth == 0:
                return False
            depth -= 1
        # This also excludes Rust extensions like (?i:...) and lazy a+?.
        can_repeat = token.lastgroup == "atom" or operator == ")"
        pos = token.end()
    return depth == 0


def _ripgrep_for_pattern(pattern: str) -> str | None:
    rg = _ripgrep_path()
    return rg if rg is not None and _uses_shared_regex_syntax(pattern) else None


def _is_excluded_directory(path: Path) -> bool:
    return any(part in EXCLUDED_DIRS for part in path.parts) or any(
        parent.as_posix().endswith(f"/{RUN_DIR}") for parent in (path, *path.parents)
    )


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

        basename_excludes = self._basename_excludes(search_path) if tool_input.recursive else ()
        if rg := _ripgrep_for_pattern(tool_input.pattern):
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
            # PCRE2 is optional, and even with it extended regex syntax can
            # differ. Retry only if rg could not compile the pattern.
            stderr = command.stderr.removeprefix("rg: ")
            if command.returncode != 2 or not stderr.startswith(RIPGREP_REGEX_ERRORS):
                return command.result
        grep_filter = (
            partial(self._filter_stdout, basename_excludes=basename_excludes) if tool_input.recursive else None
        )
        return await self._run_grep(tool_input, grep_filter)

    async def _run_grep(self, tool_input: GrepInput, stdout_filter: Callable[[str], str] | None) -> ToolResult:
        cmd = self._grep_cmd(tool_input)
        walk_with_find = tool_input.recursive
        script = None
        if walk_with_find:
            # Sending a quoted script via stdin keeps both glob patterns and
            # embedded quotes out of Git for Windows' native argv parser.
            # Keep the regex out of find -exec, which interprets {} and ;.
            script = f"export DDEV_GREP_PATTERN={shlex.quote(tool_input.pattern)}\nexec {shlex.join(cmd)}\n".encode()
            cmd = ["sh", "-s"]
        result = await run_command(
            cmd,
            timeout=self.timeout,
            stdout_filter=stdout_filter,
            stdin=script,
            kill_process_group=walk_with_find,
        )
        # Preserve grep's existing handling of nonzero exits without a tool error.
        if not result.success and result.error is None:
            return result.model_copy(update={"success": True})
        return result

    def cmd(self, tool_input: GrepInput) -> list[str]:
        if rg := _ripgrep_for_pattern(tool_input.pattern):
            return self._ripgrep_cmd(tool_input, rg)
        return self._grep_cmd(tool_input)

    def _ripgrep_cmd(self, tool_input: GrepInput, rg: str) -> list[str]:
        cmd = [rg, "-n", "--engine=auto", "--encoding=none", "--hidden", "--no-ignore", "--no-config", "--no-messages"]
        if tool_input.recursive:
            cmd.append("--json")
            for directory in EXCLUDED_DIRS:
                cmd.extend(("--glob", f"!{directory}/"))
            cmd.extend(("--glob", f"!**/{RUN_DIR}/"))
        else:
            cmd.extend(("--no-filename", "--maxdepth", "0"))
        return [*cmd, "--", tool_input.pattern, tool_input.path]

    def _grep_cmd(self, tool_input: GrepInput) -> list[str]:
        if not tool_input.recursive:
            return ["grep", *GREP_FLAGS, "--", tool_input.pattern, tool_input.path]
        return self._find_grep_cmd(tool_input.path)

    def _find_grep_cmd(self, path: str) -> list[str]:
        # GNU grep's --exclude-dir matches basenames when recursing, so it cannot
        # prune .ddev/ai-runs without also skipping other ai-runs directories.
        if path.startswith(("-", "!", "(")):
            path = f"./{path}"
        cmd = ["find", "-H", path, "-type", "d", "("]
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
