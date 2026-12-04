# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from typing import Annotated

from pydantic import Field

from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.shell.base import CmdTool


class EnvStartInput(BaseToolInput):
    integration: Annotated[str, Field(description="Integration name")]
    environment: Annotated[str, Field(description="Environment name (e.g. py3.11-1.23)")]
    dev: Annotated[bool, Field(description="Run the local check code in the Agent")] = False


class DdevEnvStartTool(CmdTool[EnvStartInput]):
    """Starts an E2E test environment for an integration: its Docker Compose services, or its kind
    cluster with the Agent inside it. Use `dev=true` to run the local check code in the Agent."""

    timeout = 1200

    @property
    def name(self) -> str:
        return "ddev_env_start"

    def cmd(self, tool_input: EnvStartInput) -> list[str]:
        cmd = ["ddev", "--no-interactive", "env", "start"]
        if tool_input.dev:
            cmd.append("--dev")
        cmd += [tool_input.integration, tool_input.environment]
        return cmd
