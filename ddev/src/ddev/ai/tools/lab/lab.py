# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

DEFAULT_TIMEOUT: Final = 120.0
# What `docker exec` prints itself when it cannot start the command (on stdout, exit 126 or 127)
# or when the daemon refuses the request (on stderr). Neither is output of the command.
EXEC_START_FAILURE: Final = b"OCI runtime exec failed"
DAEMON_ERROR: Final = b"Error response from daemon:"


@dataclass(frozen=True)
class LabCommandResult:
    """What a command printed, byte for byte, and how it exited."""

    stdout: bytes
    stderr: bytes
    exit_code: int


class LabError(Exception):
    """Raised when the lab cannot run the command, as opposed to the command failing."""


class Lab(Protocol):
    """Where a lab's commands run, independent of how the lab is deployed."""

    async def run(self, target: str, argv: Sequence[str]) -> LabCommandResult:
        """Run `argv` without a shell in `target`; raise `LabError` if the lab cannot run it."""
        ...


class DockerComposeLab:
    """Runs commands in the containers of a Docker Compose lab with `docker exec`.

    No `-t` and no `-i`: a TTY changes what many programs print (colors, column widths, paging),
    and the output must match what the check sees when it runs the program without one.
    """

    def __init__(self, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._timeout = timeout

    async def run(self, target: str, argv: Sequence[str]) -> LabCommandResult:
        running = await self._exec(
            ["docker", "inspect", "--type", "container", "--format", "{{.State.Running}}", "--", target]
        )
        if running.exit_code != 0:
            raise LabError(f"Lab container {target!r} not found: {_decode(running.stderr)}")
        if running.stdout.strip() != b"true":
            raise LabError(f"Lab container {target!r} is not running")
        # Docker stops reading its own options at the container name, so only the target needs `--`.
        result = await self._exec(["docker", "exec", "--", target, *argv])
        if result.exit_code in (126, 127) and result.stdout.startswith(EXEC_START_FAILURE):
            raise LabError(f"Docker could not start the command: {_decode(result.stdout)}")
        if result.exit_code != 0 and result.stderr.startswith(DAEMON_ERROR):
            raise LabError(f"Docker could not run the command: {_decode(result.stderr)}")
        return result

    async def _exec(self, cmd: list[str]) -> LabCommandResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as e:
            raise LabError("Command not found: 'docker'") from e
        except OSError as e:
            raise LabError(f"Cannot run docker: {e}") from e
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=self._timeout)
        except TimeoutError:
            proc.kill()
            await proc.communicate()
            raise LabError(f"Command timed out after {self._timeout:g}s: {cmd}") from None
        except asyncio.CancelledError:
            if proc.returncode is None:
                proc.kill()
            await asyncio.shield(proc.communicate())
            raise
        return LabCommandResult(stdout=stdout, stderr=stderr, exit_code=await proc.wait())


def _decode(output: bytes) -> str:
    return output.decode("utf-8", errors="replace").strip()
