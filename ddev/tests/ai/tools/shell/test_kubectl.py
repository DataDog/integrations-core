# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ddev.ai.tools.shell.kubectl import KubectlTool

KUBECONFIG = b"apiVersion: v1\nkind: Config\n"


def make_process(stdout: bytes, returncode: int = 0, stderr: bytes = b"") -> MagicMock:
    proc = MagicMock(returncode=returncode)
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    return proc


async def test_kubectl_runs_against_the_environment_kind_cluster():
    seen_kubeconfigs: list[str] = []
    processes = iter([make_process(KUBECONFIG), make_process(b"pod/crossplane-abc Running\n")])

    async def create_process(*cmd, **kwargs):
        if cmd[0] == "kubectl":
            with open(cmd[2], "rb") as f:
                seen_kubeconfigs.append(f.read())
        return next(processes)

    args = ["get", "pods", "-n", "crossplane-system", "-o", "wide"]
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=create_process)) as spawn:
        result = await KubectlTool().run({"integration": "my_check", "environment": "py3.13-2.4.3", "args": args})

    assert result.success
    assert result.data == "pod/crossplane-abc Running\n"
    kind_call, kubectl_call = spawn.await_args_list
    assert kind_call.args == ("kind", "get", "kubeconfig", "--name", "cluster-my-check-py3.13-2.4.3")
    assert kubectl_call.args[:2] == ("kubectl", "--kubeconfig")
    assert kubectl_call.args[3:] == tuple(args)
    assert kubectl_call.kwargs == {"stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE, "cwd": None}
    assert seen_kubeconfigs == [KUBECONFIG]


@pytest.mark.parametrize(
    "args",
    [
        ["apply", "-f", "manifest.yaml"],
        ["delete", "pod", "crossplane-abc"],
        ["exec", "crossplane-abc", "--", "sh"],
        ["get", "pods", "--context", "kind-other"],
        ["get", "pods", "--kubeconfig=/tmp/other"],
        ["get", "pods", "-w"],
        ["logs", "deploy/crossplane", "--follow"],
    ],
    ids=["apply", "delete", "exec", "other_context", "other_kubeconfig", "watch", "follow"],
)
async def test_kubectl_rejects_mutating_or_cluster_changing_commands(args: list[str]):
    with patch("asyncio.create_subprocess_exec", new=AsyncMock()) as spawn:
        result = await KubectlTool().run({"integration": "my_check", "environment": "py3.13", "args": args})

    assert not result.success
    spawn.assert_not_awaited()


async def test_kubectl_reports_a_missing_cluster_without_running_kubectl():
    missing = make_process(b"", returncode=1, stderr=b"ERROR: could not locate any control plane nodes")
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=missing)) as spawn:
        result = await KubectlTool().run({"integration": "my_check", "environment": "py3.13", "args": ["get", "pods"]})

    assert not result.success
    assert "cluster-my-check-py3.13" in result.error
    assert "ddev_env_start" in result.error
    assert spawn.await_count == 1
