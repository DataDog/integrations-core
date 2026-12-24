# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import httpx

from ddev.ai.agent.build import AgentRuntime
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.agent.scope import AgentRole, AgentScope
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.resources import RunResources
from ddev.ai.tools.core.artifacts import ArtifactDirs
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.http.base import HttpRequestInput, HttpRequestTool
from ddev.ai.tools.http.response_format import BufferedResponse
from tests.ai.config.utils import make_agent_config
from tests.ai.helpers import make_artifact_dirs, parse_result


def make_resources(tmp_path: Path, artifacts: ArtifactDirs) -> RunResources:
    provider = MagicMock()
    provider.build_agent.return_value = MagicMock()
    registry = AgentProviderRegistry()
    registry.register("test", provider)
    return RunResources(
        provider_registry=registry,
        file_access_policy=FileAccessPolicy(write_root=tmp_path, integration_name="sample"),
        agents={},
        events=RunEvents(),
        artifacts=artifacts,
    )


def build_runtime(resources: RunResources, owner_id: str, tools: list[str]) -> AgentRuntime:
    return resources.agent_runtime_factory.build_runtime(
        agent_config=make_agent_config(provider="test", tools=tools),
        system_prompt="system",
        process_factory=resources.process_factory,
        scope=AgentScope(owner_id=owner_id, role=AgentRole.PHASE, phase_id=owner_id),
    )


async def test_http_artifacts_are_shared_across_agent_runtimes(tmp_path: Path, monkeypatch):
    async def fake_fetch(
        self: HttpRequestTool,
        tool_input: HttpRequestInput,
        *,
        method: str,
    ) -> BufferedResponse:
        body = json.dumps({"method": method, "body": tool_input.json_body}).encode()
        return BufferedResponse(
            url=httpx.URL(tool_input.url),
            status=200,
            content_type="application/json",
            location=None,
            received_bytes=len(body),
            body=body,
            charset="utf-8",
            fetched_at=datetime.now(UTC),
        )

    monkeypatch.setattr(HttpRequestTool, "_fetch", fake_fetch)
    artifacts = make_artifact_dirs(tmp_path / "run")
    resources = make_resources(tmp_path, artifacts)
    get_runtime = build_runtime(resources, "design", ["http_get"])
    post_runtime = build_runtime(resources, "build", ["http_post", "read_file"])

    get_result = await get_runtime.tool_registry.run("http_get", {"url": "http://localhost:4200/api/openapi.json"})
    post_result = await post_runtime.tool_registry.run(
        "http_post", {"url": "http://localhost:4200/api/task_runs/filter", "json": {}}
    )

    assert get_result.success and post_result.success
    get_path = Path(parse_result(get_result.data)[0]["saved_to"])
    post_path = Path(parse_result(post_result.data)[0]["saved_to"])
    assert get_path.parent == post_path.parent
    assert get_path.is_relative_to(artifacts.execution)
    assert get_path != post_path
    assert json.loads(get_path.read_text())["method"] == "GET"
    assert json.loads(post_path.read_text())["method"] == "POST"
    assert (await post_runtime.tool_registry.run("read_file", {"path": str(get_path)})).success
