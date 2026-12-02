# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import asyncio
import os
import signal
import sys
from abc import abstractmethod
from collections.abc import Callable
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryFile
from typing import ClassVar, TypedDict

from ddev.ai.tools.core.base import BaseTool, BaseToolInput
from ddev.ai.tools.core.truncation import make_tool_result, truncate
from ddev.ai.tools.core.types import ToolResult


class SubprocessSpawnOptions(TypedDict, total=False):
    start_new_session: bool
    stdin: int


@dataclass
class CommandResult:
    result: ToolResult
    returncode: int | None = None
    stderr: str = field(default="", repr=False)


class CmdTool[TInput: BaseToolInput](BaseTool[TInput]):
    """Base for tools that execute shell commands."""

    timeout: ClassVar[int] = 10

    @abstractmethod
    def cmd(self, tool_input: TInput) -> list[str]:
        """Builds the shell command from validated tool input."""
        ...

    async def __call__(self, tool_input: TInput) -> ToolResult:
        return await run_command(self.cmd(tool_input), timeout=self.timeout)


async def run_command(
    cmd: list[str],
    timeout: int = 10,
    stdout_filter: Callable[[str], str] | None = None,
    *,
    cwd: str | None = None,
    stdin: bytes | None = None,
    kill_process_group: bool = False,
) -> ToolResult:
    command = await run_command_with_status(
        cmd, timeout, stdout_filter, cwd=cwd, stdin=stdin, kill_process_group=kill_process_group
    )
    return command.result


async def run_command_with_status(
    cmd: list[str],
    timeout: int = 10,
    stdout_filter: Callable[[str], str] | None = None,
    *,
    cwd: str | None = None,
    stdin: bytes | None = None,
    kill_process_group: bool = False,
) -> CommandResult:
    """Run a command, preserving the exit status and stderr for backend-specific handling."""
    posix_group = kill_process_group and os.name == "posix"
    windows_tree = kill_process_group and sys.platform == "win32"
    spawn_options: SubprocessSpawnOptions = {"start_new_session": True} if posix_group else {}
    if stdin is not None:
        spawn_options["stdin"] = asyncio.subprocess.PIPE

    with ExitStack() as capture:
        try:
            # Unlike pipes, file capture does not wait for surviving Windows
            # descendants to close their copies of the output handles.
            stdout_file = capture.enter_context(TemporaryFile()) if windows_tree else None
            stderr_file = capture.enter_context(TemporaryFile()) if windows_tree else None
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=stdout_file if stdout_file is not None else asyncio.subprocess.PIPE,
                stderr=stderr_file if stderr_file is not None else asyncio.subprocess.PIPE,
                cwd=cwd,
                **spawn_options,
            )
        except FileNotFoundError as e:
            if cwd is not None and (e.filename == cwd or not Path(cwd).is_dir()):
                return CommandResult(ToolResult(success=False, error=f"Working directory not found: {cwd!r}"))
            return CommandResult(ToolResult(success=False, error=f"Command not found: {cmd[0]!r}"))
        except Exception as e:
            return CommandResult(ToolResult(success=False, error=f"{type(e).__name__}: {e}"))

        def kill() -> None:
            if sys.platform != "win32" and posix_group:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            elif proc.returncode is None:
                proc.kill()

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
            if stdout_file is not None and stderr_file is not None:
                stdout_file.seek(0)
                stderr_file.seek(0)
                stdout_bytes, stderr_bytes = stdout_file.read(), stderr_file.read()
        except asyncio.TimeoutError:
            if windows_tree:
                await _stop_windows_tree(proc)
            else:
                kill()
                await proc.communicate()
            return CommandResult(ToolResult(success=False, error=f"Command timed out after {timeout}s: {cmd}"))
        except asyncio.CancelledError:
            # Shield so a repeated cancellation can't interrupt reaping the child.
            if windows_tree:
                await asyncio.shield(_stop_windows_tree(proc))
            else:
                kill()
                await asyncio.shield(proc.wait())
            raise
        except Exception as e:
            return CommandResult(ToolResult(success=False, error=f"{type(e).__name__}: {e}"))

    # errors="replace" to keep output readable in case of non-UTF-8 characters
    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")

    if stdout_filter is not None:
        stdout = stdout_filter(stdout)

    output = stdout
    if proc.returncode != 0 and stderr:
        output = (output + "\n" + stderr) if output else stderr
    elif not output and stderr:
        output = stderr

    success = proc.returncode == 0
    if not output.strip():
        result = ToolResult(success=success, data="(no output)")
    else:
        truncated = truncate(output)
        result = make_tool_result(success=success, data=truncated.output, result=truncated)
    return CommandResult(result, proc.returncode, stderr)


async def _stop_windows_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        with suppress(OSError):
            terminator = await asyncio.create_subprocess_exec(
                str(taskkill),
                "/F",
                "/T",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(terminator.wait(), timeout=3)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    terminator.kill()
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
    if proc.stdin is not None:
        proc.stdin.close()
    with suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), timeout=1)
