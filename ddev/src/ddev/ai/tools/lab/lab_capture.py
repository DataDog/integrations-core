# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import posixpath
from typing import Annotated, Final

from pydantic import AfterValidator, Field

from ddev.ai.tools.core.base import BaseTool, BaseToolInput
from ddev.ai.tools.core.truncation import truncate
from ddev.ai.tools.core.types import ToolResult

from .capture_store import CAPTURE_ID_PATTERN, CaptureStore, CaptureStoreError
from .lab import DockerComposeLab, Lab, LabCommandResult, LabError

# Launchers run another program named in later words, which would hide a shell behind them (`env -S "sh -c ..."`).
# A check never runs one, so they are refused as well instead of parsing their arguments.
REFUSED_PROGRAMS: Final = frozenset(
    {"sh", "bash", "dash", "zsh", "ksh", "mksh", "ash", "fish", "csh", "tcsh", "env", "busybox"}
)
PREVIEW_CHARS: Final = 2000


def refuse_shells(argv: list[str]) -> list[str]:
    if posixpath.basename(argv[0]) in REFUSED_PROGRAMS:
        raise ValueError(
            "Shells and launchers (env, busybox) are refused: run the program directly, the way the check will run it"
        )
    return argv


class LabCaptureInput(BaseToolInput):
    target: Annotated[
        str,
        Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", description="Lab container to run the command in"),
    ]
    argv: Annotated[
        list[str],
        Field(min_length=1, description="The exact command as a list of words, run without a shell"),
        AfterValidator(refuse_shells),
    ]
    id: Annotated[
        str | None,
        Field(
            pattern=CAPTURE_ID_PATTERN,
            description="Save the output as this capture, replacing an earlier capture with the same id. "
            "Omit to only see the output.",
        ),
    ] = None


class LabCaptureTool(BaseTool[LabCaptureInput]):
    """Runs a command in a lab container without a shell or TTY, exactly as the check will run it.
    With an id, saves stdout, stderr and the exit code byte for byte as a capture to build parsers
    and test fixtures on. A non-zero exit code is a valid result: error outputs are captures too.
    """

    def __init__(self, store: CaptureStore, lab: Lab | None = None) -> None:
        self._store = store
        self._lab = lab or DockerComposeLab()

    @property
    def name(self) -> str:
        return "lab_capture"

    async def __call__(self, tool_input: LabCaptureInput) -> ToolResult:
        try:
            result = await self._lab.run(tool_input.target, tool_input.argv)
        except LabError as e:
            return ToolResult(success=False, error=str(e))

        if tool_input.id is None:
            return _not_saved(result)
        try:
            saved = self._store.save(tool_input.id, target=tool_input.target, argv=tool_input.argv, result=result)
        except CaptureStoreError as e:
            return ToolResult(success=False, error=str(e))
        files = ", ".join(path.name for path in saved.paths)
        lines = [
            f"Saved as capture {tool_input.id!r} in {self._store.root}: {files}.",
            f"exit_code: {result.exit_code}",
            _preview("stdout", result.stdout),
            _preview("stderr", result.stderr),
        ]
        return ToolResult(success=True, data="\n\n".join(lines))


def _not_saved(result: LabCommandResult) -> ToolResult:
    stdout = truncate(_decode(result.stdout))
    stderr = truncate(_decode(result.stderr))
    lines = [
        "Not saved. To save this output as a capture, call again with an id.",
        f"exit_code: {result.exit_code}",
        f"stdout ({len(result.stdout)} bytes):\n{stdout.output}",
        f"stderr ({len(result.stderr)} bytes):\n{stderr.output}",
    ]
    hint = " ".join(part.meta.hint for part in (stdout, stderr) if part.meta is not None) or None
    return ToolResult(success=True, data="\n\n".join(lines), truncated=hint is not None, hint=hint)


def _preview(stream: str, output: bytes) -> str:
    text = _decode(output)
    if len(text) <= PREVIEW_CHARS:
        return f"{stream} ({len(output)} bytes):\n{text}"
    return f"{stream} ({len(output)} bytes, first {PREVIEW_CHARS} characters):\n{text[:PREVIEW_CHARS]}"


def _decode(output: bytes) -> str:
    # Only for showing the agent; the saved files keep the original bytes.
    return output.decode("utf-8", errors="replace")
