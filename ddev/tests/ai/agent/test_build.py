# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from unittest.mock import ANY, MagicMock

import pytest

from ddev.ai.agent.build import AgentRuntime, AgentRuntimeFactory
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.agent.scope import AgentRole, AgentScope
from ddev.ai.config.models import AgentConfig
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.fs.file_registry import FileRegistry
from ddev.ai.tools.registry import ToolRegistry
from tests.ai.config.utils import make_agent_config


@pytest.fixture
def policy(tmp_path) -> FileAccessPolicy:
    return FileAccessPolicy(write_root=tmp_path, integration_name="my_integration")


@pytest.fixture
def file_registry(policy) -> FileRegistry:
    return FileRegistry(policy=policy)


def test_runtime_factory_delegates_agent_building_and_builds_tools(file_registry):
    agent = MagicMock()
    provider = MagicMock()
    provider.build_agent.return_value = agent
    provider_registry = AgentProviderRegistry()
    provider_registry.register("custom", provider)
    factory = AgentRuntimeFactory(provider_registry=provider_registry, file_registry=file_registry)
    config = make_agent_config(provider="custom", tools=["read_file"])

    runtime = build_runtime(factory, config, scope=AgentScope("p1", AgentRole.PHASE, "p1"))

    assert runtime.agent is agent
    assert runtime.tool_registry.definitions[0]["name"] == "read_file"
    provider.build_agent.assert_called_once_with(
        config,
        tools=runtime.tool_registry,
        system_prompt=ANY,
        owner_id="p1",
    )


def test_runtime_factory_informs_agent_of_subdirectory_and_repository_root(tmp_path, monkeypatch):
    workdir = tmp_path / "ddev"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    file_registry = FileRegistry(policy=FileAccessPolicy(write_root=tmp_path, integration_name="my_integration"))
    provider = MagicMock()
    provider_registry = AgentProviderRegistry()
    provider_registry.register("test", provider)
    factory = AgentRuntimeFactory(provider_registry=provider_registry, file_registry=file_registry)

    build_runtime(factory, make_agent_config(provider="test", tools=[]), scope=AgentScope("p1", AgentRole.PHASE, "p1"))

    prompt = provider.build_agent.call_args.kwargs["system_prompt"]
    assert prompt.startswith("system\n\n")
    assert f"Process working directory: `{workdir.resolve()}`" in prompt
    assert f"Repository root this flow writes to: `{tmp_path.resolve()}`" in prompt
    assert "Relative paths passed to tools resolve against the process working directory." in prompt


def make_factory(file_registry: FileRegistry) -> AgentRuntimeFactory:
    provider = MagicMock()
    provider.build_agent.return_value = MagicMock()
    provider_registry = AgentProviderRegistry()
    provider_registry.register("test", provider)
    return AgentRuntimeFactory(provider_registry=provider_registry, file_registry=file_registry)


# Opaque stand-in: build_runtime forwards it untouched and only the spawn tool stores it.
_PROCESS_FACTORY = object()


def build_runtime(
    factory: AgentRuntimeFactory,
    config: AgentConfig,
    *,
    scope: AgentScope,
    system_prompt: str = "system",
    process_factory: object = _PROCESS_FACTORY,
) -> AgentRuntime:
    return factory.build_runtime(
        agent_config=config,
        system_prompt=system_prompt,
        process_factory=process_factory,
        scope=scope,
    )


def test_build_runtime_uses_config_tools(file_registry):
    config = make_agent_config(provider="test", tools=["read_file"])
    runtime = build_runtime(make_factory(file_registry), config, scope=AgentScope("p1", AgentRole.PHASE, "p1"))

    assert len(runtime.tool_registry.definitions) == 1
    assert runtime.tool_registry.definitions[0]["name"] == "read_file"


def test_build_runtime_propagates_context_to_tool_registry(file_registry, mocker):
    config = make_agent_config(provider="test", tools=["spawn_subagent", "spawn_identical_subagents"])
    factory = make_factory(file_registry)
    scope = AgentScope(owner_id="p1", role=AgentRole.PHASE, phase_id="p1")
    sentinel_process_factory = object()
    tool_registry = ToolRegistry([])
    from_names = mocker.patch.object(ToolRegistry, "from_names", return_value=tool_registry)

    runtime = build_runtime(
        factory,
        config,
        scope=scope,
        process_factory=sentinel_process_factory,
    )

    assert runtime.tool_registry is tool_registry
    from_names.assert_called_once_with(
        config.tools,
        scope=scope,
        file_registry=file_registry,
        agent_config=config,
        process_factory=sentinel_process_factory,
    )


async def test_runtime_factory_scopes_delete_file_tool_to_integration_root(tmp_path):
    policy = FileAccessPolicy(write_root=tmp_path, integration_name="My Integration")
    integration_root = policy._integration_root
    integration_root.mkdir()
    file_registry = FileRegistry(policy=policy)
    provider = MagicMock()
    provider.build_agent.return_value = MagicMock()
    provider_registry = AgentProviderRegistry()
    provider_registry.register("test", provider)
    factory = AgentRuntimeFactory(provider_registry=provider_registry, file_registry=file_registry)
    config = make_agent_config(provider="test", tools=["delete_file"])
    scope = AgentScope("p1", AgentRole.PHASE, "p1")

    runtime = build_runtime(factory, config, scope=scope)

    inside = integration_root / "inside.txt"
    inside.write_text("x", encoding="utf-8")
    file_registry.record(scope.owner_id, str(inside), "x")
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    file_registry.record(scope.owner_id, str(outside), "x")

    outside_result = await runtime.tool_registry.run("delete_file", {"path": str(outside)})
    assert outside_result.success is False
    assert "outside the integration directory" in outside_result.error
    assert outside.exists()

    inside_result = await runtime.tool_registry.run("delete_file", {"path": str(inside)})
    assert inside_result.success is True
    assert not inside.exists()


def test_build_runtime_reuses_shared_file_registry(file_registry):
    config = make_agent_config(provider="test", tools=["read_file", "edit_file"])
    scope = AgentScope(owner_id="owner", role=AgentRole.PHASE, phase_id="owner")
    runtime = build_runtime(make_factory(file_registry), config, scope=scope)

    for tool in runtime.tool_registry._tools.values():
        assert tool._registry is file_registry
        assert tool._owner_id == "owner"


def test_build_runtime_native_tool_in_registry(file_registry):
    config = make_agent_config(provider="test", tools=["read_file", "web_search"])
    runtime = build_runtime(make_factory(file_registry), config, scope=AgentScope("p1", AgentRole.PHASE, "p1"))

    assert runtime.tool_registry.native_tool_names == ("web_search",)
    assert len(runtime.tool_registry.definitions) == 1
    assert runtime.tool_registry.definitions[0]["name"] == "read_file"


def test_build_runtime_no_native_tools_empty_list(file_registry):
    config = make_agent_config(provider="test", tools=["read_file"])
    runtime = build_runtime(make_factory(file_registry), config, scope=AgentScope("p1", AgentRole.PHASE, "p1"))

    assert runtime.tool_registry.native_tool_names == ()


async def test_shared_registry_does_not_share_parent_read_authorization(file_registry, tmp_path):
    config = make_agent_config(provider="test", tools=[])
    path = tmp_path / "file.txt"
    path.write_text("before", encoding="utf-8")
    file_registry.record("parent", str(path), "before")

    factory = make_factory(file_registry)
    child_config = config.model_copy(update={"tools": ["edit_file"]})
    child_scope = AgentScope(owner_id="parent.sub.001-child", role=AgentRole.SUBAGENT, phase_id="parent")
    runtime = build_runtime(factory, child_config, system_prompt="sys", scope=child_scope)
    registry = runtime.tool_registry
    result = await registry.run(
        "edit_file", {"path": str(path), "edits": [{"old_string": "before", "new_string": "after"}]}
    )

    assert result.success is False
    assert "Not authorized" in result.error
    assert path.read_text(encoding="utf-8") == "before"
