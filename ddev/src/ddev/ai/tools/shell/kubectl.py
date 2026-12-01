# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
import tempfile
from typing import Annotated

from pydantic import Field

from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.core.types import ToolResult

from .base import CmdTool, run_command


class KubectlInput(BaseToolInput):
    integration: Annotated[str, Field(description="Integration name, e.g. crossplane")]
    environment: Annotated[str, Field(description="E2E environment name, e.g. py3.13-2.4.3")]
    args: Annotated[list[str], Field(min_length=1, description="Arguments after `kubectl`.")]
    cwd: Annotated[str | None, Field(description="Working directory; defaults to the flow process directory")] = None


def kind_cluster_name(integration: str, environment: str) -> str:
    """The cluster name `datadog_checks.dev.kind.kind_run` creates for an integration and environment."""
    return f"cluster-{integration.replace('_', '-')}-{environment}"


class KubectlTool(CmdTool[KubectlInput]):
    """Runs kubectl CLI arguments without a shell against the kind cluster of a running E2E
    environment. Start the environment with `ddev_env_start` first.
    Commands time out after 300 seconds; cluster operations may continue afterward.
    Avoid watching resources and following logs.
    """

    timeout = 300

    @property
    def name(self) -> str:
        return "kubectl"

    def cmd(self, tool_input: KubectlInput) -> list[str]:
        return ["kubectl", *tool_input.args]

    async def __call__(self, tool_input: KubectlInput) -> ToolResult:
        # kind_run keeps the kubeconfig in a temporary directory, so read it back from kind.
        cluster = kind_cluster_name(tool_input.integration, tool_input.environment)
        kubeconfig = await run_command(["kind", "get", "kubeconfig", "--name", cluster], timeout=30)
        if not kubeconfig.success or not kubeconfig.data:
            return ToolResult(
                success=False,
                error=(
                    f"No kind cluster named {cluster!r}. Start the environment with ddev_env_start first. "
                    f"kind output: {kubeconfig.error or kubeconfig.data}"
                ),
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            kubeconfig_path = os.path.join(temp_dir, "config")
            with open(kubeconfig_path, "w", encoding="utf-8") as f:
                f.write(kubeconfig.data)
            cmd = self.cmd(tool_input)
            return await run_command(
                [cmd[0], "--kubeconfig", kubeconfig_path, *cmd[1:]], timeout=self.timeout, cwd=tool_input.cwd
            )
