# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from pathlib import Path

from ddev.ai.tools.core.base import BaseTool, BaseToolInput
from ddev.ai.tools.core.types import ToolResult


class CwdTool(BaseTool[BaseToolInput]):
    """Return the absolute process working directory without changing it."""

    @property
    def name(self) -> str:
        return "cwd"

    async def __call__(self, tool_input: BaseToolInput) -> ToolResult:
        return ToolResult(success=True, data=str(Path.cwd()))
