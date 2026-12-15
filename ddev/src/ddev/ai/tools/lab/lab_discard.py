# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from typing import Annotated

from pydantic import Field

from ddev.ai.tools.core.base import BaseTool, BaseToolInput
from ddev.ai.tools.core.types import ToolResult

from .capture_store import CAPTURE_ID_PATTERN, CaptureStore, CaptureStoreError


class LabDiscardInput(BaseToolInput):
    id: Annotated[str, Field(pattern=CAPTURE_ID_PATTERN, description="Id of the capture to delete")]


class LabDiscardTool(BaseTool[LabDiscardInput]):
    """Deletes one capture saved by lab_capture, and nothing else."""

    def __init__(self, store: CaptureStore) -> None:
        self._store = store

    @property
    def name(self) -> str:
        return "lab_discard"

    async def __call__(self, tool_input: LabDiscardInput) -> ToolResult:
        try:
            removed = self._store.discard(tool_input.id)
        except CaptureStoreError as e:
            return ToolResult(success=False, error=str(e))
        return ToolResult(
            success=True, data=f"Discarded capture {tool_input.id!r}: {', '.join(path.name for path in removed)}."
        )
