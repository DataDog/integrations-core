# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
import tempfile
from typing import Annotated

from pydantic import Field, field_validator

from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.core.types import ToolResult

from .base import CmdTool, run_command

# kubectl uses the last value of a repeated flag, so any of these would override the injected
# kubeconfig or its credentials and could reach a cluster other than the environment's.
CLUSTER_FLAGS = frozenset(
    {
        "--as",
        "--as-group",
        "--as-uid",
        "--as-user-extra",
        "--certificate-authority",
        "--client-certificate",
        "--client-key",
        "--cluster",
        "--context",
        "--insecure-skip-tls-verify",
        "--kubeconfig",
        "--kuberc",
        "--password",
        "--proxy-url",
        "--server",
        "--tls-server-name",
        "--token",
        "--user",
        "--username",
    }
)
# `-s` is the shorthand for `--server`. Shorthands can be grouped (`-As URL`) or take an attached
# value (`-sURL`), so a single-dash argument is scanned up to the first shorthand that takes a value.
SERVER_SHORTHAND = "s"
VALUE_SHORTHANDS = frozenset("cfklLnopv")


def selects_another_cluster(arg: str) -> str | None:
    """Return the flag in `arg` that would select another cluster or credentials, if any."""
    if arg.startswith("--"):
        flag = arg.split("=", 1)[0]
        return flag if flag in CLUSTER_FLAGS else None
    if arg.startswith("-"):
        for shorthand in arg[1:]:
            if shorthand == SERVER_SHORTHAND:
                return "-s"
            if shorthand in VALUE_SHORTHANDS or not shorthand.isalpha():
                return None
    return None


class KubectlInput(BaseToolInput):
    integration: Annotated[str, Field(description="Integration name")]
    environment: Annotated[str, Field(description="Environment name (e.g. py3.13-2.4.3)")]
    args: Annotated[list[str], Field(min_length=1, description="Arguments after `kubectl`.")]
    cwd: Annotated[str | None, Field(description="Working directory; defaults to the flow process directory")] = None

    @field_validator("args")
    @classmethod
    def reject_cluster_flags(cls, args: list[str]) -> list[str]:
        # Arguments after a standalone `--` belong to the command run in a container, not to kubectl.
        kubectl_args = args[: args.index("--")] if "--" in args else args
        for arg in kubectl_args:
            if flag := selects_another_cluster(arg):
                raise ValueError(f"{flag} is not allowed: the tool always targets the environment's own cluster")
        return args


def kind_cluster_name(integration: str, environment: str) -> str:
    """The cluster name `datadog_checks.dev.kind.kind_run` creates for an integration and environment."""
    return f"cluster-{integration.replace('_', '-')}-{environment}"


class KubectlTool(CmdTool[KubectlInput]):
    """Runs kubectl CLI arguments without a shell against the kind cluster of a running E2E
    environment. Start the environment with `ddev_env_start` first.
    Flags that select another cluster or credentials are rejected.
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
        # kind_run keeps the kubeconfig in a temporary directory, so export a copy for this call.
        cluster = kind_cluster_name(tool_input.integration, tool_input.environment)
        with tempfile.TemporaryDirectory() as temp_dir:
            kubeconfig = os.path.join(temp_dir, "config")
            exported = await run_command(
                ["kind", "export", "kubeconfig", "--name", cluster, "--kubeconfig", kubeconfig]
            )
            if not exported.success:
                return exported
            cmd = self.cmd(tool_input)
            return await run_command(
                [cmd[0], "--kubeconfig", kubeconfig, *cmd[1:]], timeout=self.timeout, cwd=tool_input.cwd
            )
