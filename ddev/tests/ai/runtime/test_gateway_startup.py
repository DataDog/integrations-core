# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
import json
import traceback
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Never
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
import yaml

from ddev.ai.agent.exceptions import AgentError
from ddev.ai.agent.provider import AgentProvider, ModelAccessCheck
from ddev.ai.agent.registry import AgentProviderRegistry, build_agent_provider_registry
from ddev.ai.agent.scope import AgentRole
from ddev.ai.config.models import AgentConfig, FlowEntry, PhaseConfig, ResolvedFlow, TaskConfig
from ddev.ai.model_catalog import BindingConfig, ModelConfig, ResolvedModel, Route
from ddev.ai.phases.agentic_phase import AgenticPhase
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.react.notices import AgentStarted
from ddev.ai.run_events import Notice, RunEvents
from ddev.ai.runtime import gateway_auth
from ddev.ai.runtime.checkpoints import CheckpointManager, CheckpointStatus
from ddev.ai.runtime.connections import DirectConnection, GatewayConnection
from ddev.ai.runtime.errors import CredentialRefreshError, RefreshFailureCause
from ddev.ai.runtime.gateway_auth import LOGIN_HELP, GatewayAuthError, GatewayTokenProducer, gateway_refresh_error
from ddev.ai.runtime.manifest import (
    MANIFEST_NAME,
    LegacyResumeCancelled,
    LegacyResumeConfirmationRequired,
    SavedSelectionError,
)
from ddev.ai.runtime.notices import (
    ConfirmLegacyResume,
    GatewayLoginFailed,
    GatewayLoginInterrupted,
    LegacyResumeAction,
    LoginAction,
    RouteSelected,
    RunTimedOut,
)
from ddev.ai.runtime.orchestrator import PhaseOrchestrator
from ddev.ai.runtime.resources import RunResources
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.event_bus.exceptions import FatalProcessingError
from ddev.event_bus.shutdown import ShutdownKind
from ddev.utils import dd_auth

from .helpers import make_success_checkpoint


def _stub_dd_auth(monkeypatch: pytest.MonkeyPatch, *, available: bool = True) -> AsyncMock:
    monkeypatch.setattr(dd_auth, "find_dd_auth", lambda: "/auth-bin/dd-auth" if available else None)
    acquire_pat = AsyncMock(return_value="ddpat_testing_secret")
    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire_pat)
    return acquire_pat


class TrackingTransport(httpx2.MockTransport):
    closed = False

    async def aclose(self) -> None:
        self.closed = True
        await super().aclose()


def _gateway_registry(key: str | None = None, catalog: Path | None = None) -> AgentProviderRegistry:
    return build_agent_provider_registry(
        SimpleNamespace(anthropic_api_key=key, use_ai_gateway=True, models_catalog=catalog)
    )


def _agent(registry: AgentProviderRegistry, model: str) -> AgentConfig:
    return AgentConfig.model_validate({"model": model}, context={"provider_registry": registry})


@pytest.mark.parametrize("missing", [None, "binding", "key"])
async def test_missing_dd_auth_uses_direct_only_when_all_selected_models_can_run(tmp_path, monkeypatch, missing):
    models = {
        "wide": {
            "provider": "anthropic",
            "context_window": 1_000_000,
            "bindings": {
                "direct": {"protocol": "anthropic-messages", "model": "wide-direct"},
            },
        },
        "narrow": {
            "provider": "anthropic",
            "context_window": 200_000,
            "bindings": {
                "direct": {"protocol": "anthropic-messages", "model": "narrow-direct"},
                "ai-gateway": {"protocol": "anthropic-messages", "model": "anthropic/narrow-gateway"},
            },
        },
    }
    if missing == "binding":
        del models["narrow"]["bindings"]["direct"]
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(yaml.safe_dump({"models": models, "aliases": {"default": "wide"}}))
    registry = _gateway_registry(None if missing == "key" else "direct-secret", catalog)
    agents = {name: _agent(registry, name) for name in ("default", "narrow")}
    acquire_pat = _stub_dd_auth(monkeypatch, available=False)
    events = RunEvents()
    notices: list[RouteSelected] = []

    async def collect(notice: RouteSelected) -> None:
        notices.append(notice)

    events.subscribe(RouteSelected, collect)
    resources = RunResources(registry, FileAccessPolicy(tmp_path, "demo"), agents, events, run_root=tmp_path)
    routes = []
    try:
        if missing is None:
            manifest, checks = await resources.prepare(routes.append, initial_agent="default")
            assert manifest.route.effective is Route.DIRECT
            assert not checks
            (route,) = routes
            assert [notice.route for notice in notices] == [route]
            assert route.requested is Route.AI_GATEWAY
            assert route.effective is Route.DIRECT
            assert "dd-auth was not found on PATH" in route.describe()
            assert "AI Gateway access was not checked" in route.describe()
        else:
            reason = "no 'direct' binding" if missing == "binding" else "No direct credential"
            with pytest.raises(GatewayAuthError, match=rf"Direct fallback unavailable: .*{reason}"):
                await resources.prepare(routes.append, initial_agent="default")
            assert not routes
            assert not notices
        acquire_pat.assert_not_awaited()
    finally:
        await resources.close()


async def test_gateway_startup_probes_the_adapter_for_the_initial_agent(tmp_path, monkeypatch):
    acquire_pat = _stub_dd_auth(monkeypatch)
    registry = AgentProviderRegistry(requested_route=Route.AI_GATEWAY)
    agents = {}
    bound_adapters = {}
    for name in ("provider-a", "provider-b"):
        configured = Mock(spec=AgentProvider)
        bound = Mock(spec=AgentProvider)
        configured.supported_models.return_value = bound.supported_models.return_value = frozenset({name})
        configured.for_run.return_value = bound
        registry.register(name, configured)
        agents[name] = _agent(registry, name)
        route = Route.AI_GATEWAY
        binding = BindingConfig(protocol="messages", model=f"{name}/binding")
        model = ModelConfig(provider=name, context_window=100_000, bindings={route: binding})
        selection = ResolvedModel(canonical=name, route=route, model=model, binding=binding)
        bound.prepare_config.return_value = agents[name].bind_model(selection, max_tokens=4096)
        bound_adapters[name] = bound
    expected = ModelAccessCheck(200, "provider-b/binding", True)

    async def check_access(config: AgentConfig) -> ModelAccessCheck:
        acquire_pat.assert_awaited_once()
        return expected

    bound_adapters["provider-b"].check_access.side_effect = check_access
    resources = RunResources(registry, FileAccessPolicy(tmp_path, "demo"), agents, RunEvents(), run_root=tmp_path)

    try:
        _, checks = await resources.prepare(lambda _: None, initial_agent="provider-b")
        assert checks == [expected]
        bound_adapters["provider-a"].check_access.assert_not_awaited()
        bound_adapters["provider-b"].check_access.assert_awaited_once()
    finally:
        await resources.close()


def _orchestrator(
    tmp_path: Path,
    transport: TrackingTransport,
    monkeypatch,
    *,
    has_direct_key: bool = True,
    has_dd_auth: bool = True,
    flow: ResolvedFlow | None = None,
    resume: bool = False,
    events: RunEvents | None = None,
    max_timeout: str | None = None,
    catalog: Path | None = None,
) -> PhaseOrchestrator:
    _stub_dd_auth(monkeypatch, available=has_dd_auth)
    monkeypatch.setattr("ddev.ai.runtime.preflight.GatewayConnection", partial(GatewayConnection, transport=transport))
    monkeypatch.setattr("ddev.ai.runtime.preflight.DirectConnection", partial(DirectConnection, transport=transport))
    registry = _gateway_registry("direct-secret" if has_direct_key else None, catalog)
    phases = PhaseRegistry()
    phases.register("AgenticPhase", AgenticPhase)
    if flow is None:
        flow = ResolvedFlow(
            name="demo",
            agents={"writer": _agent(registry, "haiku")},
            flow=[FlowEntry(phase="run")],
            phases={"run": PhaseConfig(name="run", agent="writer", tasks=[TaskConfig(name="task", prompt="Run task")])},
            variables={},
        )
    return PhaseOrchestrator(
        resolved_flow=flow,
        phase_registry=phases,
        checkpoint_path=tmp_path / "checkpoints.yaml",
        runtime_variables={"max_timeout": max_timeout} if max_timeout is not None else {},
        provider_registry=registry,
        file_access_policy=FileAccessPolicy(tmp_path, "demo"),
        events=events or RunEvents(),
        prepare_run_directory=None if resume else lambda: (tmp_path / "checkpoints.yaml").unlink(missing_ok=True),
        grace_period=0,
        resume=resume,
    )


async def test_preflight_rejects_later_agent_without_gateway_binding_before_run_state_changes(tmp_path, monkeypatch):
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "gateway": {
                        "provider": "anthropic",
                        "context_window": 100_000,
                        "bindings": {
                            "ai-gateway": {"protocol": "anthropic-messages", "model": "anthropic/gateway"},
                        },
                    },
                    "direct": {
                        "provider": "anthropic",
                        "context_window": 100_000,
                        "bindings": {
                            "direct": {"protocol": "anthropic-messages", "model": "direct"},
                        },
                    },
                }
            }
        )
    )
    registry = _gateway_registry(catalog=catalog)
    flow = ResolvedFlow(
        name="demo",
        agents={"first": _agent(registry, "gateway"), "later": _agent(registry, "direct")},
        flow=[FlowEntry(phase="first"), FlowEntry(phase="later", dependencies=["first"])],
        phases={
            name: PhaseConfig(name=name, agent=name, tasks=[TaskConfig(name="task", prompt="Run task")])
            for name in ("first", "later")
        },
        variables={},
    )
    transport = TrackingTransport(Mock(side_effect=AssertionError("Preflight should fail before probing")))
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch, flow=flow, catalog=catalog)
    checkpoint = tmp_path / "checkpoints.yaml"
    checkpoint.write_text("existing run")

    with pytest.raises(FatalProcessingError, match=r"Agent 'later'.*no 'ai-gateway' binding"):
        await orchestrator.run_async()

    assert checkpoint.read_text() == "existing run"
    assert not (tmp_path / "phase").exists()


def _message(model: str) -> dict:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def _event_stream(events: list[tuple[str, dict]]) -> httpx2.Response:
    stream = "".join(f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n" for name, data in events)
    return httpx2.Response(200, text=stream, headers={"content-type": "text/event-stream"})


def _stream_message(
    message: dict, *, tool_call: dict | None = None, blocks: list[dict] | None = None, stop_reason: str = "end_turn"
) -> httpx2.Response:
    events = [("message_start", {"message": {**message, "stop_reason": None}})]
    content = list(blocks) if blocks is not None else ([] if tool_call else [{"type": "text", "text": "Done"}])
    if tool_call is not None:
        content.append({"type": "tool_use", "id": "toolu_test", **tool_call})
        stop_reason = "tool_use"
    for index, block in enumerate(content):
        start = dict(block)
        tool_input = start.pop("input", None)
        if tool_input is not None:
            start["input"] = {}
        events.append(("content_block_start", {"index": index, "content_block": start}))
        if tool_input is not None:
            delta = {"type": "input_json_delta", "partial_json": json.dumps(tool_input)}
            events.append(("content_block_delta", {"index": index, "delta": delta}))
        events.append(("content_block_stop", {"index": index}))
    events.extend(
        [
            ("message_delta", {"delta": {"stop_reason": stop_reason}, "usage": {"output_tokens": 1}}),
            ("message_stop", {}),
        ]
    )
    return _event_stream(events)


async def test_gateway_streams_research_and_local_tools_with_binding_headers(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("DD_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "Anthropic-Beta: feature-a, shared")
    source = tmp_path / "metrics.txt"
    source.write_text("demo_requests_total 42\n", encoding="utf-8")
    models = {}
    for name, headers in (("wide", {"ANTHROPIC-BETA": "shared, context-1m-2025-08-07"}), ("plain", {})):
        models[name] = {
            "provider": "anthropic",
            "context_window": 100_000,
            "max_output_tokens": 8192,
            "bindings": {
                "ai-gateway": {"protocol": "anthropic-messages", "model": f"anthropic/{name}", "headers": headers}
            },
        }
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(yaml.safe_dump({"models": models}), encoding="utf-8")
    registry = _gateway_registry(catalog=catalog)
    config = {"model": "wide", "max_tokens": 2048, "tools": ["read_file", "web_search", "web_fetch"]}
    flow = ResolvedFlow(
        name="demo",
        agents={
            "writer": AgentConfig.model_validate(config, context={"provider_registry": registry}),
            "plain": _agent(registry, "plain"),
        },
        flow=[FlowEntry(phase="write"), FlowEntry(phase="plain", dependencies=["write"])],
        phases={
            "write": PhaseConfig(
                name="write",
                agent="writer",
                context_compact_threshold_pct=70,
                tasks=[
                    TaskConfig(name="research", prompt="Research metrics"),
                    TaskConfig(name="verify", prompt="Verify"),
                ],
            ),
            "plain": PhaseConfig(name="plain", agent="plain", tasks=[TaskConfig(name="check", prompt="Check")]),
        },
        variables={},
    )
    url = "https://docs.example/metrics"
    search = {"type": "web_search_result", "url": url, "title": "Metrics", "encrypted_content": "opaque"}
    search_blocks = [
        {"type": "server_tool_use", "id": "srvtoolu_search", "name": "web_search", "input": {"query": "demo metrics"}},
        {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_search", "content": [search]},
    ]
    fetched = {
        "type": "web_fetch_result",
        "url": url,
        "retrieved_at": "2026-11-01T00:00:00Z",
        "content": {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "Requests"}},
    }
    fetch_blocks = [
        {"type": "server_tool_use", "id": "srvtoolu_fetch", "name": "web_fetch", "input": {"url": url}},
        {"type": "web_fetch_tool_result", "tool_use_id": "srvtoolu_fetch", "content": fetched},
        {
            "type": "text",
            "text": "Request counter",
            "citations": [
                {
                    "type": "web_search_result_location",
                    "url": url,
                    "title": "Metrics",
                    "cited_text": "Requests",
                    "encrypted_index": "opaque",
                }
            ],
        },
    ]
    message = _message("wide")
    replies = iter(
        [
            httpx2.Response(200, json=message),
            _stream_message(message, blocks=search_blocks, stop_reason="pause_turn"),
            _stream_message(
                message, blocks=fetch_blocks, tool_call={"name": "read_file", "input": {"path": str(source)}}
            ),
            _stream_message(
                {**message, "usage": {"input_tokens": 68_000, "cache_read_input_tokens": 4_000, "output_tokens": 1}}
            ),
            _stream_message(message, blocks=[{"type": "text", "text": "Compacted research"}]),
            _stream_message(message),
            _stream_message(message),
            _stream_message(_message("plain")),
            _stream_message(_message("plain")),
        ]
    )
    bodies = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert request.url == "https://ai-gateway.datadoghq.com/ai/v1/messages"
        assert request.headers["ml-app-id"] == "togo"
        assert request.headers["authorization"] == "Bearer ddpat_testing_secret"
        assert "x-api-key" not in request.headers
        body = json.loads(request.content)
        bodies.append((body, request.headers["anthropic-beta"]))
        reply = next(replies)
        reply.headers["request-id"] = f"req_{len(bodies)}"
        return reply

    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch, has_direct_key=False, flow=flow, catalog=catalog)
    await orchestrator.run_async()

    requests, beta_headers = zip(*bodies, strict=True)
    probe, initial, continued, tool_result, compact, after_compact, _, plain, _ = requests
    assert not probe.get("stream")
    assert all(body["stream"] for body in requests[1:])
    assert [body["model"] for body in requests] == ["anthropic/wide"] * 7 + ["anthropic/plain"] * 2
    expected_flags = ["feature-a", "shared"]
    assert [[flag.strip() for flag in header.split(",")] for header in beta_headers] == [
        [*expected_flags, "context-1m-2025-08-07"],
    ] * 7 + [expected_flags] * 2
    assert all(body["max_tokens"] == 2048 for body in (initial, continued, tool_result, compact, after_compact))
    assert {tool["name"]: tool["type"] for tool in initial["tools"] if "type" in tool} == {
        "web_search": "web_search_20250305",
        "web_fetch": "web_fetch_20250910",
    }
    static_cache = {"type": "ephemeral", "ttl": "1h"}
    assert initial["system"][0]["cache_control"] == initial["tools"][-1]["cache_control"] == static_cache
    assert continued["messages"][-1]["content"][-1]["content"][0]["encrypted_content"] == "opaque"
    result_block = tool_result["messages"][-1]["content"][0]
    assert (result_block["tool_use_id"], result_block["content"], result_block["cache_control"]) == (
        "toolu_test",
        "0: demo_requests_total 42\n",
        {"type": "ephemeral"},
    )
    assert not result_block["is_error"]
    assert "tools" not in compact
    assert after_compact["messages"][1] == {"role": "assistant", "content": "Compacted research"}
    assert plain["messages"][-1]["content"][0]["text"].endswith("\n\nCheck")
    agent_log = (tmp_path / "phase" / "write.jsonl").read_text(encoding="utf-8")
    records = [json.loads(line) for line in agent_log.splitlines()]
    start = next(record for record in records if record["event"] == "start")
    assert start["model_selection"]["wire_model"] == "anthropic/wide"
    assert start["route"]["effective"] == "ai-gateway"
    compacted = next(record for record in records if record["event"] == "after_compact")
    assert compacted["model_responses"] == [{"request_id": "req_5", "routed_model": "wide"}]
    research = next(record for record in records if record["event"] == "agent_response")
    assert research["model_responses"] == [
        {"request_id": "req_2", "routed_model": "wide"},
        {"request_id": "req_3", "routed_model": "wide"},
    ]
    assert research["web_searches"] == [{"query": "demo metrics", "result_count": 1, "error": None}]
    assert research["web_fetches"] == [{"url": url, "retrieved_at": fetched["retrieved_at"], "error": None}]
    assert research["web_citations"] == [{"url": url, "title": "Metrics", "cited_text": "Requests"}]
    assert CheckpointManager(tmp_path / "checkpoints.yaml").successful_phases() == {"write", "plain"}


@pytest.mark.parametrize("has_dd_auth", [True, False], ids=["gateway", "direct-fallback"])
async def test_phase_keeps_startup_route_and_model_across_credential_refresh(tmp_path, monkeypatch, has_dd_auth):
    requests = []
    model = "claude-haiku-4-5-20251001"
    message = _message(model)
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(gateway_auth, "time", SimpleNamespace(time=lambda: clock.now))

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        expected_model = f"anthropic/{model}" if has_dd_auth else "claude-haiku-4-5"
        stream_request = body.get("stream", False)
        expected_token = "direct-secret"
        if has_dd_auth:
            expected_token = "ddpat_refreshed" if stream_request else "ddpat_testing_secret"
        assert body["model"] == expected_model
        assert request.headers["authorization"] == f"Bearer {expected_token}"
        requests.append(stream_request)
        if not stream_request:
            clock.now += gateway_auth.TOKEN_USE_WINDOW
            return httpx2.Response(200, json=message)

        return _stream_message(message)

    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(
        tmp_path, transport, monkeypatch, has_direct_key=not has_dd_auth, has_dd_auth=has_dd_auth
    )
    acquire_pat = AsyncMock(side_effect=["ddpat_testing_secret", "ddpat_refreshed"])
    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire_pat)
    await orchestrator.run_async()

    if has_dd_auth:
        assert requests[0] is False
        requests = requests[1:]
    assert requests and all(requests)
    assert acquire_pat.await_count == (2 if has_dd_auth else 0)
    assert CheckpointManager(tmp_path / "checkpoints.yaml").read()["run"].status is CheckpointStatus.SUCCESS
    assert transport.closed


@pytest.mark.parametrize(
    ("denial", "expected_error", "expected_message"),
    [
        ("refresh", CredentialRefreshError, "could not be refreshed"),
        ("http-403", GatewayAuthError, r"denied access \(HTTP 403\)"),
    ],
)
async def test_subagent_gateway_denial_ends_run_and_keeps_completed_phase_checkpoint(
    tmp_path, monkeypatch, caplog, denial, expected_error, expected_message
):
    registry = _gateway_registry()
    tool_name = "spawn_identical_subagents"
    writer = _agent(registry, "haiku").model_copy(update={"tools": [tool_name]})
    flow = ResolvedFlow(
        name="demo",
        agents={"writer": writer},
        flow=[FlowEntry(phase="plan"), FlowEntry(phase="write", dependencies=["plan"])],
        phases={
            name: PhaseConfig(name=name, agent="writer", tasks=[TaskConfig(name=name, prompt=name)])
            for name in ("plan", "write")
        },
        variables={},
    )
    checkpoints = CheckpointManager(tmp_path / "checkpoints.yaml")
    completed_checkpoint = None
    subagent_running = False
    events = RunEvents()

    async def mark_subagent(notice: AgentStarted) -> None:
        nonlocal subagent_running
        subagent_running = notice.scope.role is AgentRole.SUBAGENT

    events.subscribe(AgentStarted, mark_subagent)

    async def token_for(provider: str, *, startup: bool = False) -> str:
        if denial == "refresh" and subagent_running:
            raise gateway_refresh_error(RefreshFailureCause.LOGIN_TIMED_OUT)
        return "ddpat_testing_secret"

    producer = Mock(spec=GatewayTokenProducer, available=True)
    producer.token_for.side_effect = token_for
    producer.token_for_probe.return_value = "ddpat_testing_secret"
    monkeypatch.setattr("ddev.ai.runtime.preflight.GatewayTokenProducer", lambda _events: producer)
    message = _message("claude-haiku-4-5-20251001")

    def handle(request: httpx2.Request) -> httpx2.Response:
        nonlocal completed_checkpoint
        if not json.loads(request.content).get("stream"):
            return httpx2.Response(200, json=message)
        if completed_checkpoint is None and (completed_checkpoint := checkpoints.read().get("plan")) is not None:
            return _stream_message(
                message,
                tool_call={
                    "name": tool_name,
                    "input": {
                        "system_prompt": "Help the writer",
                        "assignments": [{"name": "review", "prompt": "Review the plan"}],
                    },
                },
            )
        if denial == "http-403" and subagent_running:
            return httpx2.Response(403, text="ddpat_testing_secret")
        return _stream_message(message)

    orchestrator = _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch, flow=flow, events=events)
    with pytest.raises(expected_error, match=expected_message) as caught:
        await orchestrator.run_async()

    assert str(caught.value) in caplog.text
    assert "ddpat_testing_secret" not in str(caught.value) + caplog.text
    assert checkpoints.successful_phases() == {"plan"}
    assert checkpoints.read()["plan"] == completed_checkpoint


@pytest.mark.parametrize(
    ("status", "replacement", "attempts", "message"),
    [
        (401, "ddpat_testing_secret", 1, "returned the same unusable credential"),
        (401, "ddpat_replacement", 2, r"rejected the replacement credential \(HTTP 401\)"),
        (403, "ddpat_replacement", 1, r"denied access \(HTTP 403\)"),
    ],
    ids=["same-pat", "replacement-denied", "forbidden"],
)
async def test_gateway_denial_stops_startup_and_does_not_expose_tokens(
    tmp_path, monkeypatch, caplog, status, replacement, attempts, message
):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    checkpoint = run_dir / "checkpoints.yaml"
    checkpoint.write_text("previous run")
    handle = AsyncMock(side_effect=lambda _: httpx2.Response(status, text="ddpat_testing_secret"))
    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(run_dir, transport, monkeypatch)
    acquire = AsyncMock(side_effect=["ddpat_testing_secret", replacement])
    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire)
    with pytest.raises(FatalProcessingError, match=message) as caught:
        await orchestrator.run_async()

    assert "ddpat_testing_secret" not in str(caught.value) + caplog.text
    if status == 401:
        assert "dd-auth --no-cache" in str(caught.value)
    assert list(run_dir.iterdir()) == [checkpoint]
    assert checkpoint.read_text() == "previous run"
    assert handle.await_count == attempts
    assert acquire.await_count == (2 if status == 401 else 1)
    assert transport.closed


@pytest.mark.parametrize("rejected", [False, True], ids=["initial-acquisition", "probe-reacquisition"])
async def test_startup_login_failure_guides_user_to_retry_original_action(tmp_path, monkeypatch, rejected):
    handle = AsyncMock(return_value=httpx2.Response(401))
    events = RunEvents()
    events.respond(GatewayLoginFailed.answered_by(AsyncMock(return_value=LoginAction.CANCEL)))
    orchestrator = _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch, events=events)
    problem = dd_auth.DdAuthNoBrowserError()
    acquire = AsyncMock(side_effect=["ddpat_old", problem] if rejected else [problem])
    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire)

    with pytest.raises(CredentialRefreshError) as caught:
        await orchestrator.run_async()

    assert caught.value.login_cancelled
    command = "dd-auth --no-cache -- true" if rejected else "dd-auth -- true"
    assert f"Run {command} in a terminal" in str(caught.value)
    assert "choose the same action as before (Launch or Resume)" in str(caught.value)
    assert not (tmp_path / "checkpoints.yaml").exists()
    assert handle.await_count == int(rejected)


async def test_startup_probe_reacquires_outside_probe_before_retry(tmp_path, monkeypatch):
    acquire = _stub_dd_auth(monkeypatch)
    acquire.side_effect = ["ddpat_old", dd_auth.DdAuthNoBrowserError(), "ddpat_new"]
    tokens_sent = []
    model = "claude-haiku-4-5-20251001"

    def handle(request: httpx2.Request) -> httpx2.Response:
        tokens_sent.append(request.headers["Authorization"])
        return httpx2.Response(401) if len(tokens_sent) == 1 else httpx2.Response(200, json=_message(model))

    transport = TrackingTransport(handle)
    monkeypatch.setattr("ddev.ai.runtime.preflight.GatewayConnection", partial(GatewayConnection, transport=transport))
    registry = _gateway_registry()
    agent = _agent(registry, "haiku")
    check_access = AgentProviderRegistry.check_access
    inside_probe = False

    async def probe(registry: AgentProviderRegistry, config: AgentConfig) -> ModelAccessCheck:
        nonlocal inside_probe
        inside_probe = True
        try:
            return await check_access(registry, config)
        finally:
            inside_probe = False

    async def retry(_: GatewayLoginFailed) -> LoginAction:
        assert not inside_probe
        return LoginAction.RETRY

    monkeypatch.setattr(AgentProviderRegistry, "check_access", probe)
    events = RunEvents()
    respond = AsyncMock(side_effect=retry)
    events.respond(GatewayLoginFailed.answered_by(respond))
    resources = RunResources(registry, FileAccessPolicy(tmp_path, "demo"), {"agent": agent}, events, run_root=tmp_path)
    try:
        _, (check,) = await resources.prepare(lambda _: None, initial_agent="agent")
    finally:
        await resources.close()

    assert check.status == 200
    assert tokens_sent == ["Bearer ddpat_old", "Bearer ddpat_new"]
    assert [call.kwargs["rejected_pat"] for call in acquire.await_args_list] == [None, "ddpat_old", "ddpat_old"]
    respond.assert_awaited_once()


@pytest.mark.parametrize(
    ("network_error", "message"),
    [
        (httpx2.ConnectError, "AI Gateway startup connection failed."),
        (httpx2.ReadTimeout, "AI Gateway startup check timed out."),
    ],
)
async def test_gateway_startup_reports_network_failure_without_transport_details(
    tmp_path, monkeypatch, network_error, message
):
    handle = AsyncMock(side_effect=network_error("private transport detail"))
    orchestrator = _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch)

    with pytest.raises(FatalProcessingError) as caught:
        await orchestrator.run_async()

    assert f"{message} Retry the run. {LOGIN_HELP}" in str(caught.value)
    assert "private transport detail" not in str(caught.value)
    handle.assert_awaited_once()


@pytest.mark.parametrize("resume", [False, True], ids=["fresh", "resume"])
async def test_gateway_probes_first_pending_agent_in_dependency_order(tmp_path, monkeypatch, resume):
    registry = _gateway_registry()
    agents = {"writer": _agent(registry, "sonnet"), "reader": _agent(registry, "haiku")}
    flow = ResolvedFlow(
        name="demo",
        agents=dict(reversed(agents.items())) if resume else agents,
        flow=[FlowEntry(phase="read"), FlowEntry(phase="write", dependencies=["read"])],
        phases={
            "write": PhaseConfig(name="write", agent="writer", tasks=[TaskConfig(name="write", prompt="Write")]),
            "read": PhaseConfig(name="read", agent="reader", tasks=[TaskConfig(name="read", prompt="Read")]),
        },
        variables={},
    )
    checkpoint = tmp_path / "checkpoints.yaml"
    CheckpointManager(checkpoint).write_phase_checkpoint("read", make_success_checkpoint())
    previous_state = checkpoint.read_text()
    denied_model = "claude-sonnet-5" if resume else "claude-haiku-4-5-20251001"
    requested_models = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        binding = json.loads(request.content)["model"]
        requested_models.append(binding)
        _, _, model = binding.partition("/")
        if model == denied_model:
            return httpx2.Response(403)
        return httpx2.Response(200, json=_message(model))

    events = RunEvents()
    if resume:
        events.respond(ConfirmLegacyResume.answered_by(AsyncMock(return_value=LegacyResumeAction.RESUME)))
    orchestrator = _orchestrator(
        tmp_path, TrackingTransport(handle), monkeypatch, flow=flow, resume=resume, events=events
    )
    with pytest.raises(FatalProcessingError, match=r"denied access \(HTTP 403\)"):
        await orchestrator.run_async()

    assert requested_models == [f"anthropic/{denied_model}"]
    assert checkpoint.read_text() == previous_state
    assert not (tmp_path / MANIFEST_NAME).exists()


@pytest.mark.parametrize("outcome", ["available", "denied", "missing-header", "renamed"])
async def test_resume_uses_saved_binding_after_catalog_and_route_changes(tmp_path, monkeypatch, caplog, outcome):
    caplog.set_level("INFO")
    catalog = tmp_path / "catalog.yaml"
    saved_model = {
        "provider": "anthropic",
        "context_window": 1_000_000,
        "max_input_tokens": 999_000,
        "max_output_tokens": 10_000,
        "bindings": {
            "direct": {
                "protocol": "anthropic-messages",
                "model": "saved-wire",
                "headers": {"Anthropic-Beta": "initial-flag-a", "anthropic-beta": "initial-flag-b"},
            },
        },
    }
    models = {"wide": saved_model}
    catalog.write_text(yaml.safe_dump({"models": models, "aliases": {"selected": "wide"}}))

    def make_flow(max_tokens: int) -> ResolvedFlow:
        registry = _gateway_registry(catalog=catalog)
        return ResolvedFlow(
            name="demo",
            agents={
                "writer": AgentConfig.model_validate(
                    {"model": "selected", "max_tokens": max_tokens}, context={"provider_registry": registry}
                )
            },
            flow=[FlowEntry(phase="run")],
            phases={"run": PhaseConfig(name="run", agent="writer", tasks=[TaskConfig(name="task", prompt="Run")])},
            variables={},
        )

    def launch(request: httpx2.Request) -> httpx2.Response:
        flags = {flag.strip() for flag in request.headers["anthropic-beta"].split(",")}
        assert {"initial-flag-a", "initial-flag-b"} <= flags
        return _stream_message(_message("saved-wire"))

    orchestrator = _orchestrator(
        tmp_path, TrackingTransport(launch), monkeypatch, has_dd_auth=False, flow=make_flow(2048), catalog=catalog
    )
    await orchestrator.run_async()
    path = tmp_path / MANIFEST_NAME
    previous_manifest = path.read_bytes()
    manifest = json.loads(previous_manifest)
    route = manifest["route"]
    assert route == {
        "requested": "ai-gateway",
        "effective": "direct",
        "fallback_reason": "dd-auth was not found on PATH.",
    }
    assert manifest["agents"]["writer"] == {
        "requested_model": "selected",
        "canonical_model": "wide",
        "provider": "anthropic",
        "protocol": "anthropic-messages",
        "wire_model": "saved-wire",
        "context_window": 1_000_000,
        "max_input_tokens": 999_000,
        "max_output_tokens": 10_000,
        "max_tokens": 2048,
        "reasoning_effort": None,
        "pricing": None,
        "header_names": ["anthropic-beta"],
    }
    assert "Model selection: writer: selected → wide · saved-wire" in caplog.text
    assert b"direct-secret" not in previous_manifest
    assert b"initial-flag-" not in previous_manifest

    checkpoint = tmp_path / "checkpoints.yaml"
    checkpoint.unlink()
    models["replacement"] = {
        "provider": "anthropic",
        "context_window": 200_000,
        "bindings": {"direct": {"protocol": "anthropic-messages", "model": "replacement-wire"}},
    }
    saved_model["bindings"]["direct"]["headers"] = {"X-New": "not-in-original-selection"}
    if outcome != "missing-header":
        saved_model["bindings"]["direct"]["headers"].update(
            {"Anthropic-Beta": "current-flag-a", "anthropic-beta": "current-flag-b"}
        )
    if outcome == "renamed":
        models["wide-renamed"] = models.pop("wide")
    catalog.write_text(yaml.safe_dump({"models": models, "aliases": {"selected": "replacement"}}))
    requests = []

    def resume(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "api.anthropic.com"
        flags = {flag.strip() for flag in request.headers["anthropic-beta"].split(",")}
        assert {"current-flag-a", "current-flag-b"} <= flags
        assert not {"initial-flag-a", "initial-flag-b"} & flags
        assert "x-new" not in request.headers
        body = json.loads(request.content)
        requests.append((body["model"], body["max_tokens"]))
        if outcome == "denied":
            return httpx2.Response(403)
        message = _message("saved-wire")
        return _stream_message(message) if body.get("stream") else httpx2.Response(200, json=message)

    orchestrator = _orchestrator(
        tmp_path, TrackingTransport(resume), monkeypatch, flow=make_flow(4096), catalog=catalog, resume=True
    )
    if outcome == "available":
        await orchestrator.run_async()
        assert requests[0] == ("saved-wire", 1)
        assert requests[1:] and set(requests[1:]) == {("saved-wire", 2048)}
    else:
        cause = {
            "denied": "HTTP 403",
            "missing-header": "missing catalog headers: anthropic-beta",
            "renamed": "The saved model 'wide' is missing from the catalog",
        }[outcome]
        with pytest.raises(SavedSelectionError, match=cause) as caught:
            await orchestrator.run_async()
        if outcome == "renamed":
            assert "Restore that catalog entry" in str(caught.value)
        assert "Restore access to the saved selection" in str(caught.value)
        assert "choose Launch" in str(caught.value)
        assert requests == ([("saved-wire", 1)] if outcome == "denied" else [])
        assert not checkpoint.exists()
    assert path.read_bytes() == previous_manifest


@pytest.mark.parametrize("action", [None, LegacyResumeAction.CANCEL, LegacyResumeAction.RESUME])
async def test_legacy_resume_requires_confirmation_before_startup(tmp_path, monkeypatch, action):
    checkpoint = tmp_path / "checkpoints.yaml"
    CheckpointManager(checkpoint).write_phase_checkpoint("previous", make_success_checkpoint())
    original = checkpoint.read_bytes()
    files = set(tmp_path.iterdir())
    events = RunEvents()
    prompted = False

    async def answer(_: ConfirmLegacyResume) -> LegacyResumeAction:
        nonlocal prompted
        prompted = True
        assert checkpoint.read_bytes() == original
        assert not (tmp_path / MANIFEST_NAME).exists()
        assert action is not None
        return action

    if action is not None:
        events.respond(ConfirmLegacyResume.answered_by(answer))

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert prompted
        body = json.loads(request.content)
        if body.get("stream"):
            assert (tmp_path / MANIFEST_NAME).is_file()
            return _stream_message(_message(body["model"]))
        assert not (tmp_path / MANIFEST_NAME).exists()
        return httpx2.Response(200, json=_message(body["model"]))

    orchestrator = _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch, resume=True, events=events)
    if action is LegacyResumeAction.RESUME:
        await orchestrator.run_async()
        manifest = json.loads((tmp_path / MANIFEST_NAME).read_bytes())
        assert manifest["agents"]["writer"]["requested_model"] == "haiku"
    else:
        error = LegacyResumeCancelled if action is not None else LegacyResumeConfirmationRequired
        with pytest.raises(error):
            await orchestrator.run_async()
        assert set(tmp_path.iterdir()) == files
        assert checkpoint.read_bytes() == original


@pytest.mark.parametrize("cancel_at", ["acquisition", "probe", "refresh"])
async def test_gateway_startup_cancellation_leaves_run_state_untouched(tmp_path, monkeypatch, caplog, cancel_at):
    caplog.set_level("INFO")
    started = asyncio.Event()

    async def wait_until_cancelled(_: object, **kwargs: object) -> Never:
        started.set()
        await asyncio.Future()
        raise AssertionError("Startup should have been cancelled")

    checkpoint = tmp_path / "checkpoints.yaml"
    checkpoint.write_text("previous run")
    handle = AsyncMock(side_effect=wait_until_cancelled)
    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch)
    if cancel_at == "acquisition":
        monkeypatch.setattr(dd_auth, "acquire_datadog_pat", wait_until_cancelled)
    elif cancel_at == "refresh":
        handle.side_effect = None
        handle.return_value = httpx2.Response(401)

        async def acquire_pat(_: str, **kwargs: object) -> str:
            if not handle.await_count:
                return "ddpat_old"
            return await wait_until_cancelled(None)

        monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire_pat)
    run = asyncio.create_task(orchestrator.run_async())
    async with asyncio.timeout(1):
        await started.wait()
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run

    assert checkpoint.read_text() == "previous run"
    if cancel_at in {"acquisition", "refresh"}:
        assert "choose the same action as before (Launch or Resume)" in caplog.text
    if cancel_at == "acquisition":
        handle.assert_not_awaited()
    else:
        assert transport.closed


async def test_gateway_login_does_not_extend_run_timeout(tmp_path, monkeypatch):
    prompt_open = asyncio.Event()
    prompt_closed = asyncio.Event()
    now = 0.0

    def startup_check(_: httpx2.Request) -> httpx2.Response:
        nonlocal now
        now += gateway_auth.TOKEN_USE_WINDOW
        return httpx2.Response(200, json=_message("claude-haiku-4-5-20251001"))

    async def resolve(_: GatewayLoginFailed) -> LoginAction:
        prompt_open.set()
        try:
            await asyncio.Future()
        finally:
            prompt_closed.set()
        raise AssertionError("Login prompt should have been cancelled")

    events = RunEvents()
    events.respond(GatewayLoginFailed.answered_by(resolve))
    notices: list[Notice] = []

    async def record(notice: Notice) -> None:
        notices.append(notice)

    events.subscribe(GatewayLoginInterrupted, record)
    events.subscribe(RunTimedOut, record)
    transport = TrackingTransport(startup_check)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch, events=events, max_timeout="60")
    monkeypatch.setattr(gateway_auth, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(
        dd_auth, "acquire_datadog_pat", AsyncMock(side_effect=["ddpat_old", dd_auth.DdAuthNoBrowserError()])
    )
    remaining_time = orchestrator._remaining_time
    monkeypatch.setattr(
        orchestrator, "_remaining_time", lambda start: remaining_time(start - 60 if prompt_open.is_set() else start)
    )
    async with asyncio.timeout(3):
        await orchestrator.run_async()

    assert prompt_closed.is_set() and transport.closed
    shutdown = orchestrator.shutdown_request
    assert shutdown is not None and shutdown.kind is ShutdownKind.TIMED_OUT
    assert [type(notice) for notice in notices] == [GatewayLoginInterrupted, RunTimedOut]
    timeout = notices[-1]
    assert isinstance(timeout, RunTimedOut)
    assert "max_timeout of 60.0s" in str(timeout.error)


async def test_gateway_redacts_error_events_from_a_successful_http_stream(tmp_path, monkeypatch, caplog):
    diagnostic = "private gateway diagnostic"
    message = _message("claude-haiku-4-5-20251001")

    def handle(request: httpx2.Request) -> httpx2.Response:
        if not json.loads(request.content).get("stream"):
            return httpx2.Response(200, json=message)
        return _event_stream(
            [
                ("message_start", {"message": {**message, "stop_reason": None}}),
                ("error", {"error": {"type": "api_error", "message": diagnostic}}),
            ]
        )

    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch, has_direct_key=False)
    with pytest.raises(AgentError, match="Anthropic Messages stream returned an error") as caught:
        await orchestrator.run_async()

    agent_log = (tmp_path / "phase" / "run.jsonl").read_text(encoding="utf-8")
    assert "Anthropic Messages stream returned an error" in agent_log
    assert diagnostic not in agent_log
    assert diagnostic not in caplog.text
    assert diagnostic not in "".join(traceback.format_exception(caught.value))
    assert transport.closed


async def test_gateway_stream_failure_closes_connection_without_replaying_generation(tmp_path, monkeypatch):
    model = "claude-haiku-4-5-20251001"
    message = _message(model)
    requests = []

    class InterruptedStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            event = {"type": "message_start", "message": message}
            yield f"event: message_start\ndata: {json.dumps(event)}\n\n".encode()
            raise httpx2.ReadError("connection interrupted")

    def handle(request: httpx2.Request) -> httpx2.Response:
        stream = json.loads(request.content).get("stream", False)
        requests.append(stream)
        if stream:
            return httpx2.Response(200, stream=InterruptedStream(), headers={"content-type": "text/event-stream"})
        return httpx2.Response(200, json=message)

    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch)
    with pytest.raises(httpx2.ReadError, match="connection interrupted"):
        await orchestrator.run_async()

    assert requests == [False, True]
    assert transport.closed
