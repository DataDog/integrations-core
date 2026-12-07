# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import asyncio
from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from ddev.ai.tools.core.base import BaseTool, BaseToolInput
from ddev.ai.tools.core.truncation import make_tool_result, truncate
from ddev.ai.tools.core.types import ToolResult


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
) -> ToolResult:
    command = await run_command_with_status(cmd, timeout, stdout_filter, cwd=cwd)
    return command.result


async def run_command_with_status(
    cmd: list[str],
    timeout: int = 10,
    stdout_filter: Callable[[str], str] | None = None,
    *,
    cwd: str | None = None,
) -> CommandResult:
    """Run a command, preserving the exit status and stderr for backend-specific handling."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=cwd
        )
    except FileNotFoundError as e:
        if cwd is not None and (e.filename == cwd or not Path(cwd).is_dir()):
            return CommandResult(ToolResult(success=False, error=f"Working directory not found: {cwd!r}"))
        return CommandResult(ToolResult(success=False, error=f"Command not found: {cmd[0]!r}"))
    except Exception as e:
        return CommandResult(ToolResult(success=False, error=f"{type(e).__name__}: {e}"))

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        if proc.returncode is None:
            proc.kill()
        await proc.communicate()
        return CommandResult(ToolResult(success=False, error=f"Command timed out after {timeout}s: {cmd}"))
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
        # Shield so a repeated cancellation can't interrupt reaping the child.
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
