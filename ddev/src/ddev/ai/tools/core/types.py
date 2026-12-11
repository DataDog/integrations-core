# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from dataclasses import dataclass

from pydantic import BaseModel


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_schema: dict[str, object]


class ToolResult(BaseModel):
    """Validated result of a tool call."""

    success: bool
    data: str | None = None
    error: str | None = None
    # Set (non-None) to ask ReActProcess to end the run instead of feeding this result back to the agent.
    stop_reason: str | None = None
    truncated: bool = False
    total_size: int | None = None
    shown_size: int | None = None
    hint: str | None = None
    total_input_tokens: int = 0
    total_output_tokens: int = 0
