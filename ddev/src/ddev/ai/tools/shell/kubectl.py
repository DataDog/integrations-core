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
# Flags that are always booleans and commonly precede the `--` of `kubectl exec`.
STDIN_TTY_FLAGS = frozenset({"-i", "-t", "-it", "-ti", "--stdin", "--tty"})


def selects_another_cluster(arg: str) -> str | None:
    """Return the flag in `arg` that would select another cluster or credentials, if any."""
    if arg.startswith("--"):
        flag = arg.split("=", 1)[0]
        return flag if flag in CLUSTER_FLAGS else None
    # `-s` is the shorthand for `--server`. Shorthands can be grouped (`-As URL`, `-fs URL`) or take an
    # attached value (`-sURL`), and whether a letter takes a value depends on the subcommand, so any `s`
    # before the first `=` is rejected. Values containing an `s` can be passed separately (`-o json`).
    if arg.startswith("-") and "s" in arg[1:].split("=", 1)[0]:
        return "-s"
    return None


def kubectl_flag_args(args: list[str]) -> list[str]:
    """The arguments kubectl parses as its own, up to the `--` that starts a container command.

    kubectl takes the argument after a flag such as `--namespace` as that flag's value even when it is
    `--`, so a `--` only ends kubectl's flags when the argument before it is not a flag, already has its
    value attached (`--container=app`), or is one of the boolean flags of `kubectl exec`.
    """
    for index, arg in enumerate(args):
        if arg == "--":
            previous = args[index - 1] if index else ""
            if not previous.startswith("-") or "=" in previous or previous in STDIN_TTY_FLAGS:
                return args[:index]
    return args


class KubectlInput(BaseToolInput):
    integration: Annotated[str, Field(description="Integration name")]
    environment: Annotated[str, Field(description="Environment name (e.g. py3.13-2.4.3)")]
    args: Annotated[list[str], Field(min_length=1, description="Arguments after `kubectl`.")]
    cwd: Annotated[str | None, Field(description="Working directory; defaults to the flow process directory")] = None

    @field_validator("args")
    @classmethod
    def reject_cluster_flags(cls, args: list[str]) -> list[str]:
        for arg in kubectl_flag_args(args):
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
