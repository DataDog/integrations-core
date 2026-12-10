# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
from pathlib import Path
from typing import Any

from pytest import MonkeyPatch
from pytest_mock import MockerFixture

from ddev.ai.agent.base import BaseAgent
from ddev.ai.agent.build import AgentRuntime
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.agent.scope import AgentRole, AgentScope
from ddev.ai.agent.types import AgentResponse, StopReason, TokenUsage, ToolResultMessage
from ddev.ai.react.factory import ReActProcessFactory
from ddev.ai.react.notices import ContextCleared
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.agent_log import AgentLogger
from ddev.ai.runtime.resources import RunResources
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.registry import ToolRegistry
from tests.ai.config.utils import make_agent_config


class _StubAgent(BaseAgent[Any]):
    def __init__(self, name: str) -> None:
        super().__init__(name=name, system_prompt="", tools=ToolRegistry([]))

    async def send(
        self, content: str | list[ToolResultMessage], allowed_tools: list[str] | None = None
    ) -> AgentResponse:
        raise AssertionError("send should not be called")


async def test_created_process_emits_scoped_notices_on_run_pipe(tmp_path):
    calls: list[dict] = []

    def runtime_builder(*, agent_config, system_prompt, process_factory, scope):
        calls.append(
            {
                "agent_config": agent_config,
                "system_prompt": system_prompt,
                "process_factory": process_factory,
                "scope": scope,
            }
        )
        return AgentRuntime(agent=_StubAgent(scope.owner_id), tool_registry=ToolRegistry([]))

    events = RunEvents()
    cleared: list[AgentScope] = []

    async def record(notice: ContextCleared) -> None:
        cleared.append(notice.scope)

    events.subscribe(ContextCleared, record)
    factory = ReActProcessFactory(runtime_builder, events, policy=FileAccessPolicy(tmp_path, "my_integration"))

    scope = AgentScope(owner_id="p1.sub.001-x", role=AgentRole.SUBAGENT, phase_id="p1")
    config = make_agent_config(tools=["read_file"])
    process = factory.create(scope=scope, agent_config=config, system_prompt="be helpful")

    await process.reset()

    assert cleared == [scope]

    assert len(calls) == 1
    assert calls[0]["scope"] is scope
    assert calls[0]["agent_config"] is config
    assert calls[0]["system_prompt"] == "be helpful"
    # The factory injects itself so nested spawn tools can create children.
    assert calls[0]["process_factory"] is factory


async def test_task_prompts_include_path_context_from_a_repository_subdirectory(
    tmp_path: Path, monkeypatch: MonkeyPatch, mocker: MockerFixture
):
    workdir = tmp_path / "ddev"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    scope = AgentScope(owner_id="p1", role=AgentRole.PHASE, phase_id="p1")
    agent = _StubAgent(scope.owner_id)
    provider = mocker.Mock()
    provider.supported_models.return_value = []
    provider.build_agent.return_value = agent
    providers = AgentProviderRegistry()
    providers.register("test", provider)
    config = make_agent_config(provider="test", tools=[])
    events = RunEvents()
    log_root = tmp_path / "logs"
    logger = AgentLogger(log_root)
    logger.subscribe(events)
    resources = RunResources(
        providers, FileAccessPolicy(tmp_path, "my_integration"), {"agent": config}, events, run_root=tmp_path
    )
    response = AgentResponse(
        stop_reason=StopReason.END_TURN,
        text="Done",
        tool_calls=[],
        usage=TokenUsage(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0),
    )
    send = mocker.patch.object(agent, "send", return_value=response)
    process = resources.process_factory.create(scope=scope, agent_config=config, system_prompt="Be helpful.")

    try:
        await process.start("Find the integration.")
        await process.start("Update the integration.")
        await process.run_once("Summarize the work.")
    finally:
        logger.close()

    assert provider.build_agent.call_args.kwargs["system_prompt"] == "Be helpful."
    prompts = [call.args[0] for call in send.await_args_list]
    records = (log_root / "phase" / "p1.jsonl").read_text(encoding="utf-8").splitlines()
    assert [
        record["prompt"] for record in map(json.loads, records) if record["event"] == "before_agent_send"
    ] == prompts
    for prompt, task in zip(
        prompts, ("Find the integration.", "Update the integration.", "Summarize the work."), strict=True
    ):
        assert f"Process working directory: `{workdir.resolve()}`" in prompt
        assert f"Repository root this flow writes to: `{tmp_path.resolve()}`" in prompt
        assert "Relative paths passed to tools resolve against the process working directory." in prompt
        assert prompt.endswith(task)


async def test_task_prompts_show_the_integration_folder_as_it_is_at_the_start_of_each_task(
    tmp_path: Path, mocker: MockerFixture
):
    scope = AgentScope(owner_id="p1", role=AgentRole.PHASE, phase_id="p1")
    agent = _StubAgent(scope.owner_id)
    provider = mocker.Mock()
    provider.supported_models.return_value = []
    provider.build_agent.return_value = agent
    providers = AgentProviderRegistry()
    providers.register("test", provider)
    config = make_agent_config(provider="test", tools=[])
    resources = RunResources(
        providers, FileAccessPolicy(tmp_path, "my_integration"), {"agent": config}, RunEvents(), run_root=tmp_path
    )
    response = AgentResponse(
        stop_reason=StopReason.END_TURN,
        text="Done",
        tool_calls=[],
        usage=TokenUsage(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0),
    )
    send = mocker.patch.object(agent, "send", return_value=response)
    process = resources.process_factory.create(scope=scope, agent_config=config, system_prompt="Be helpful.")
    integration_root = tmp_path / "my_integration"

    await process.start("First task.")
    (integration_root / "datadog_checks").mkdir(parents=True)
    (integration_root / "datadog_checks" / "check.py").write_text("")
    await process.start("Second task.")

    first, second = (call.args[0] for call in send.await_args_list)
    assert f"The integration folder `{integration_root}` does not exist yet." in first
    assert f"The integration folder `{integration_root}` already contains these files:" in second
    assert "check.py" in second
    assert "`replace_if_existing`" in second
