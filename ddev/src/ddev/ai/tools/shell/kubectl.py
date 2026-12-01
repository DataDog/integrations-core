# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
import tempfile
from typing import Annotated

from pydantic import Field, field_validator

from ddev.ai.tools.core.base import BaseTool, BaseToolInput
from ddev.ai.tools.core.types import ToolResult

from .base import run_command

# Read-only subcommands. Installing and changing workloads belongs in the environment fixture,
# so the cluster state a test sees is always reproducible from code.
ALLOWED_SUBCOMMANDS = frozenset(
    {
        "api-resources",
        "api-versions",
        "describe",
        "events",
        "explain",
        "get",
        "logs",
        "top",
        "version",
        "wait",
    }
)

# Flags that would point kubectl at another cluster or block until the timeout.
FORBIDDEN_FLAGS = frozenset(
    {
        "--as",
        "--as-group",
        "--cluster",
        "--context",
        "--follow",
        "--kubeconfig",
        "--server",
        "--token",
        "--user",
        "--watch",
        "--watch-only",
        "-f",
        "-s",
        "-w",
    }
)


class KubectlInput(BaseToolInput):
    integration: Annotated[str, Field(description="Integration name, e.g. crossplane")]
    environment: Annotated[str, Field(description="Hatch environment name, e.g. py3.13-2.4.3")]
    args: Annotated[
        list[str],
        Field(
            min_length=1,
            description=(
                f"Arguments after `kubectl`. The first must be one of: {', '.join(sorted(ALLOWED_SUBCOMMANDS))}."
            ),
        ),
    ]

    @field_validator("args")
    @classmethod
    def check_args(cls, args: list[str]) -> list[str]:
        if args[0] not in ALLOWED_SUBCOMMANDS:
            raise ValueError(
                f"kubectl subcommand {args[0]!r} is not allowed; use one of {', '.join(sorted(ALLOWED_SUBCOMMANDS))}"
            )
        for arg in args[1:]:
            flag = arg.split("=", 1)[0]
            if flag in FORBIDDEN_FLAGS:
                raise ValueError(f"kubectl flag {flag!r} is not allowed")
        return args


def kind_cluster_name(integration: str, environment: str) -> str:
    """The cluster name `datadog_checks.dev.kind.kind_run` creates for this integration and environment."""
    return f"cluster-{integration.replace('_', '-')}-{environment}"


class KubectlTool(BaseTool[KubectlInput]):
    """Runs a read-only kubectl command against the kind cluster of a running E2E environment.
    Start the environment with `ddev_env_start` first. Allowed subcommands: get, describe, logs,
    events, top, wait, explain, api-resources, api-versions, version. Watching and following are
    not allowed; use `--tail` for logs. Commands time out after 120 seconds.
    """

    timeout = 120

    @property
    def name(self) -> str:
        return "kubectl"

    async def __call__(self, tool_input: KubectlInput) -> ToolResult:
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
            return await run_command(
                ["kubectl", "--kubeconfig", kubeconfig_path, *tool_input.args], timeout=self.timeout
            )
