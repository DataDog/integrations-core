# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ddev.ai.tools.shell.kubectl import KubectlTool


def make_process(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> MagicMock:
    proc = MagicMock(returncode=returncode)
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    return proc


@pytest.mark.parametrize("explicit_cwd", [False, True])
async def test_kubectl_executes_literal_arguments_against_the_environment_cluster(tmp_path: Path, explicit_cwd: bool):
    cwd = str(tmp_path / "manifests dir") if explicit_cwd else None
    # Arguments after a standalone `--` belong to the container command, so `--server` there is allowed.
    args = ["exec", "pod/app", "--", "sh", "-c", "$(echo unsafe); echo unsafe", "--server", "*"]
    raw: dict[str, object] = {"integration": "my_check", "environment": "py3.13-2.4.3", "args": args}
    if explicit_cwd:
        raw["cwd"] = cwd

    with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=make_process())) as create:
        result = await KubectlTool().run(raw)

    assert result.success
    export_call, kubectl_call = create.await_args_list
    assert export_call.args[:6] == (
        "kind",
        "export",
        "kubeconfig",
        "--name",
        "cluster-my-check-py3.13-2.4.3",
        "--kubeconfig",
    )
    assert kubectl_call.args == ("kubectl", "--kubeconfig", export_call.args[6], *args)
    assert kubectl_call.kwargs == {"stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE, "cwd": cwd}


@pytest.mark.parametrize(
    "args",
    [
        ["get", "pods", "--kubeconfig", "/home/me/.kube/config"],
        ["get", "pods", "--kubeconfig=/home/me/.kube/config"],
        ["get", "pods", "--server", "https://prod:6443"],
        ["get", "pods", "-s", "https://prod:6443"],
        ["get", "pods", "--server=https://prod:6443"],
        ["get", "pods", "--token", "secret"],
        ["get", "pods", "--context", "prod"],
    ],
    ids=["kubeconfig", "kubeconfig_equals", "server", "server_short", "server_equals", "token", "context"],
)
async def test_kubectl_rejects_flags_that_select_another_cluster(args: list[str]):
    with patch("asyncio.create_subprocess_exec", new=AsyncMock()) as create:
        result = await KubectlTool().run({"integration": "my_check", "environment": "py3.13", "args": args})

    assert not result.success
    create.assert_not_awaited()


async def test_kubectl_reports_a_missing_cluster_without_running_kubectl():
    missing = make_process(returncode=1, stderr=b'ERROR: could not locate any control plane nodes for cluster "x"')
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=missing)) as create:
        result = await KubectlTool().run({"integration": "my_check", "environment": "py3.13", "args": ["get", "pods"]})

    assert not result.success
    assert "could not locate any control plane nodes" in result.data
    assert create.await_count == 1
