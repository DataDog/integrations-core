# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import asyncio
import os
import signal
import sys
from abc import abstractmethod
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import ClassVar, TypedDict

from ddev.ai.tools.core.base import BaseTool, BaseToolInput
from ddev.ai.tools.core.truncation import make_tool_result, truncate
from ddev.ai.tools.core.types import ToolResult


class SubprocessSpawnOptions(TypedDict, total=False):
    start_new_session: bool
    env: Mapping[str, str]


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
    env: Mapping[str, str] | None = None,
    kill_process_group: bool = False,
) -> ToolResult:
    # Commands that launch workers need a private group so none retain the
    # stdout or stderr pipes after the parent is killed.
    kill_process_group = kill_process_group and os.name == "posix"
    spawn_options: SubprocessSpawnOptions = {"start_new_session": True} if kill_process_group else {}
    if env is not None:
        spawn_options["env"] = env
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=cwd, **spawn_options
        )
    except FileNotFoundError as e:
        if cwd is not None and (e.filename == cwd or not Path(cwd).is_dir()):
            return ToolResult(success=False, error=f"Working directory not found: {cwd!r}")
        return ToolResult(success=False, error=f"Command not found: {cmd[0]!r}")
    except Exception as e:
        return ToolResult(success=False, error=f"{type(e).__name__}: {e}")

    def kill() -> None:
        if sys.platform != "win32" and kill_process_group:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        elif proc.returncode is None:
            proc.kill()

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        kill()
        await proc.communicate()
        return ToolResult(success=False, error=f"Command timed out after {timeout}s: {cmd}")
    except asyncio.CancelledError:
        # Shield so a repeated cancellation can't interrupt reaping the child.
        kill()
        await asyncio.shield(proc.wait())
        raise
    except Exception as e:
        return ToolResult(success=False, error=f"{type(e).__name__}: {e}")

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

    if not output.strip():
        return ToolResult(success=proc.returncode == 0, data="(no output)")

    result = truncate(output)
    return make_tool_result(success=proc.returncode == 0, data=result.output, result=result)
