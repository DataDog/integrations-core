# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Annotated
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import Field

from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.core.truncation import MAX_CHARS
from ddev.ai.tools.core.types import ToolResult
from ddev.ai.tools.shell.base import CmdTool, run_command

from .helpers import make_proc

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def patch_proc(proc: MagicMock):
    return patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc))


async def _raise_timeout(coro, *args, **kwargs):
    coro.close()
    raise asyncio.TimeoutError()


# ---------------------------------------------------------------------------
# Minimal CmdTool subclass for testing
# ---------------------------------------------------------------------------


class GreetInput(BaseToolInput):
    name: Annotated[str, Field(description="Name to greet")]


class GreetTool(CmdTool[GreetInput]):
    """Greet someone."""

    @property
    def name(self) -> str:
        return "greet"

    def cmd(self, tool_input: GreetInput) -> list[str]:
        return ["echo", f"hello {tool_input.name}"]


class SlowGreetTool(GreetTool):
    timeout = 60


@pytest.fixture
def proc() -> MagicMock:
    return make_proc(returncode=0, stdout=b"hello\n")


@pytest.fixture
def greet_tool() -> GreetTool:
    return GreetTool()


@pytest.fixture
def slow_greet_tool() -> SlowGreetTool:
    return SlowGreetTool()


# ---------------------------------------------------------------------------
# run_command — output and exit code handling
# ---------------------------------------------------------------------------


async def test_run_command_success(proc):
    with patch_proc(proc):
        result = await run_command(["echo", "hello"])
    assert result.success is True
    assert result.data == "hello\n"
    assert result.truncated is False


async def test_run_command_failure_combines_stdout_and_stderr():
    proc = make_proc(returncode=1, stdout=b"partial\n", stderr=b"error\n")
    with patch_proc(proc):
        result = await run_command(["cmd"])
    assert result.success is False
    assert "partial" in result.data
    assert "error" in result.data


async def test_run_command_failure_stderr_only_when_no_stdout():
    proc = make_proc(returncode=1, stdout=b"", stderr=b"fatal error\n")
    with patch_proc(proc):
        result = await run_command(["cmd"])
    assert result.success is False and result.data == "fatal error\n"


async def test_run_command_ignores_stderr_on_zero_exit():
    proc = make_proc(returncode=0, stdout=b"out\n", stderr=b"warning\n")
    with patch_proc(proc):
        result = await run_command(["cmd"])
    assert result.success is True
    assert "warning" not in result.data


async def test_run_command_stderr_included_when_stdout_empty_on_success():
    proc = make_proc(returncode=0, stdout=b"", stderr=b"info: initialized\n")
    with patch_proc(proc):
        result = await run_command(["cmd"])
    assert result.success is True
    assert result.data == "info: initialized\n"


@pytest.mark.parametrize(
    "returncode,stdout,stderr",
    [
        (0, b"", b""),
        (0, b"   \n  ", b""),
        (1, b"", b""),
    ],
)
async def test_run_command_empty_output(returncode, stdout, stderr):
    proc = make_proc(returncode=returncode, stdout=stdout, stderr=stderr)
    with patch_proc(proc):
        result = await run_command(["cmd"])
    assert result.data == "(no output)"


# ---------------------------------------------------------------------------
# run_command — exceptions
# ---------------------------------------------------------------------------


async def test_run_command_not_found():
    with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError()):
        result = await run_command(["nonexistent"])
    assert result.success is False
    assert "Command not found" in result.error
    assert "nonexistent" in result.error


@pytest.mark.parametrize("filename_available", [False, True])
async def test_run_command_reports_missing_working_directory(tmp_path: Path, filename_available: bool):
    cwd = str(tmp_path / "missing")

    error = FileNotFoundError(2, "No such file or directory", cwd if filename_available else None)
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=error)):
        result = await run_command(["cmd"], cwd=cwd)

    assert result.success is False
    assert result.error == f"Working directory not found: {cwd!r}"


async def test_run_command_timeout():
    proc = make_proc()
    proc.returncode = None
    with patch_proc(proc):
        with patch("asyncio.wait_for", new=_raise_timeout):
            result = await run_command(["sleep", "100"], timeout=5)
    assert result.success is False
    assert "5s" in result.error
    proc.kill.assert_called_once()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups are required")
async def test_run_command_timeout_kills_descendants_holding_the_pipes():
    cmd = [sys.executable, "-c", "import subprocess; subprocess.Popen(['sleep', '10'])"]
    result = await asyncio.wait_for(run_command(cmd, timeout=1, kill_process_group=True), timeout=4)
    assert result.success is False
    assert result.error is not None and result.error.startswith("Command timed out after 1s:")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process-tree cleanup is required")
async def test_run_command_windows_timeout_kills_descendant_inheriting_output(tmp_path: Path):
    child_pid_file = tmp_path / "child-pid"
    parent = (
        "import subprocess, sys, time; from pathlib import Path; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "Path(sys.argv[1]).write_text(str(child.pid)); time.sleep(30)"
    )
    cmd = [sys.executable, "-c", parent, str(child_pid_file)]

    result = await asyncio.wait_for(run_command(cmd, timeout=2, kill_process_group=True), timeout=8)

    assert result.success is False
    assert result.error is not None and result.error.startswith("Command timed out after 2s:")
    pid = child_pid_file.read_text()
    tasks = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=5)
    assert f',"{pid}",'.encode() not in tasks


async def test_run_command_cancellation_kills_child():
    started: asyncio.Future[asyncio.subprocess.Process] = asyncio.get_running_loop().create_future()
    real_exec = asyncio.create_subprocess_exec

    async def capture_exec(*args, **kwargs):
        proc = await real_exec(*args, **kwargs)
        started.set_result(proc)
        return proc

    with patch("asyncio.create_subprocess_exec", new=capture_exec):
        task = asyncio.create_task(run_command(["sleep", "30"], timeout=300))
        proc = await asyncio.wait_for(started, timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert proc.returncode is not None


async def test_run_command_unexpected_exception():
    with patch("asyncio.create_subprocess_exec", side_effect=OSError("permission denied")):
        result = await run_command(["cmd"])
    assert result.success is False
    assert "OSError" in result.error
    assert "permission denied" in result.error


# ---------------------------------------------------------------------------
# run_command — truncation
# ---------------------------------------------------------------------------


async def test_run_command_truncation():
    large = ("x" * 80 + "\n") * 700
    proc = make_proc(stdout=large.encode())
    with patch_proc(proc):
        result = await run_command(["cmd"])
    assert result.truncated is True
    assert result.total_size == len(large)
    assert result.shown_size == len(result.data)
    assert result.hint is not None


async def test_run_command_no_truncation_at_limit():
    proc = make_proc(stdout=("x" * MAX_CHARS).encode())
    with patch_proc(proc):
        result = await run_command(["cmd"])
    assert result.truncated is False
    assert result.total_size is None
    assert result.hint is None


# ---------------------------------------------------------------------------
# CmdTool
# ---------------------------------------------------------------------------


def test_cmd_tool_timeouts(greet_tool: GreetTool, slow_greet_tool: SlowGreetTool):
    assert GreetTool.timeout == 10  # default timeout
    assert SlowGreetTool.timeout == 60  # custom timeout


async def test_cmd_tool_dispatches_with_correct_timeout(greet_tool: GreetTool, slow_greet_tool: SlowGreetTool):
    for tool, expected_timeout in [(greet_tool, 10), (slow_greet_tool, 60)]:
        with patch(
            "ddev.ai.tools.shell.base.run_command", new=AsyncMock(return_value=ToolResult(success=True))
        ) as mock_run:
            await tool.run({"name": "world"})
        mock_run.assert_called_once_with(["echo", "hello world"], timeout=expected_timeout)
