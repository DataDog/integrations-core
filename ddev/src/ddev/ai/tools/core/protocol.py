# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from typing import Protocol

from .types import ToolDefinition, ToolResult


class ToolProtocol(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def truncated_call_hint(self) -> str | None: ...
    @property
    def definition(self) -> ToolDefinition: ...
    async def run(self, raw: dict[str, object]) -> ToolResult: ...
