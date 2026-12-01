# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.shell.kubectl import KubectlTool

KUBECONFIG = b"apiVersion: v1\nkind: Config\n"


def make_tool(tmp_path: Path) -> KubectlTool:
    return KubectlTool(FileAccessPolicy(write_root=tmp_path, integration_name="my_check"))


def make_process(stdout: bytes, returncode: int = 0, stderr: bytes = b"") -> MagicMock:
    proc = MagicMock(returncode=returncode)
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    return proc


@pytest.mark.parametrize("explicit_cwd", [False, True])
async def test_kubectl_executes_literal_arguments_against_the_environment_cluster(tmp_path: Path, explicit_cwd: bool):
    cwd = str(tmp_path / "manifests dir") if explicit_cwd else None
    args = ["get", "pods", "-n", "crossplane-system", "-l", "$(echo unsafe); echo unsafe", "*"]
    raw: dict[str, object] = {"environment": "py3.13-2.4.3", "args": args}
    if explicit_cwd:
        raw["cwd"] = cwd

    seen_kubeconfigs: list[bytes] = []

    async def create_process(*cmd, **kwargs):
        if cmd[0] == "kind":
            return make_process(KUBECONFIG)
        with open(cmd[2], "rb") as f:
            seen_kubeconfigs.append(f.read())
        return make_process(b"")

    with patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=create_process)) as create:
        await make_tool(tmp_path).run(raw)

    kind_call, kubectl_call = create.await_args_list
    assert kind_call.args == ("kind", "get", "kubeconfig", "--name", "cluster-my-check-py3.13-2.4.3")
    assert kubectl_call.args[:2] == ("kubectl", "--kubeconfig")
    assert kubectl_call.args[3:] == tuple(args)
    assert kubectl_call.kwargs == {"stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE, "cwd": cwd}
    assert seen_kubeconfigs == [KUBECONFIG]


async def test_kubectl_reports_a_missing_cluster_without_running_kubectl(tmp_path: Path):
    missing = make_process(b"", returncode=1, stderr=b"ERROR: could not locate any control plane nodes")
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=missing)) as create:
        result = await make_tool(tmp_path).run({"environment": "py3.13", "args": ["get", "pods"]})

    assert not result.success
    assert "cluster-my-check-py3.13" in result.error
    assert "ddev_env_start" in result.error
    assert create.await_count == 1
