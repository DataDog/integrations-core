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
from ddev.ai.agent.registry import AgentProviderRegistry, build_agent_provider_registry
from ddev.ai.agent.scope import AgentRole
from ddev.ai.config.engine import ConfigurationEngine
from ddev.ai.config.models import AgentConfig, FlowEntry, PhaseConfig, ResolvedFlow, TaskConfig
from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import Route
from ddev.ai.phases.agentic_phase import AgenticPhase
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.react.notices import AgentStarted
from ddev.ai.run_events import Notice, RunEvents
from ddev.ai.runtime import gateway_auth
from ddev.ai.runtime.checkpoints import CheckpointManager, CheckpointStatus
from ddev.ai.runtime.connections import DirectConnection, GatewayConnection
from ddev.ai.runtime.errors import CredentialRefreshError, RefreshFailureCause
from ddev.ai.runtime.gateway_auth import GatewayAuthError, GatewayTokenProducer, gateway_refresh_error
from ddev.ai.runtime.model_selection import MODEL_SELECTION_NAME, SavedSelectionError
from ddev.ai.runtime.notices import (
    DdAuthAction,
    DdAuthMissing,
    GatewayLoginFailed,
    GatewayLoginInterrupted,
    LoginAction,
    PreflightFailed,
    RunTimedOut,
)
from ddev.ai.runtime.orchestrator import PhaseOrchestrator
from ddev.ai.runtime.preflight import API_KEY_FALLBACK
from ddev.ai.runtime.resources import RunResources
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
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


def _dd_auth_catalog(tmp_path: Path, *, direct_binding: bool = True) -> Path:
    bindings = {"ai-gateway": {"protocol": "anthropic-messages", "model": "anthropic/wide"}}
    if direct_binding:
        bindings["direct"] = {"protocol": "anthropic-messages", "model": "wide-direct"}
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(
        yaml.safe_dump(
            {"models": {"wide": {"provider": "anthropic", "context_window": 1_000_000, "bindings": bindings}}}
        )
    )
    return catalog


def _record_dd_auth_questions(events: RunEvents) -> list[DdAuthMissing]:
    questions: list[DdAuthMissing] = []

    async def collect(question: DdAuthMissing) -> None:
        questions.append(question)

    events.subscribe(DdAuthMissing, collect)
    return questions


@pytest.mark.parametrize(
    "answer", [*DdAuthAction, None], ids=[*(action.name.lower() for action in DdAuthAction), "unanswered"]
)
async def test_missing_dd_auth_waits_for_the_users_choice(tmp_path, monkeypatch, answer):
    registry = _gateway_registry("direct-secret", _dd_auth_catalog(tmp_path))
    paths = iter([None])
    monkeypatch.setattr(dd_auth, "find_dd_auth", lambda: next(paths, "/auth-bin/dd-auth"))
    acquire_pat = AsyncMock(return_value="ddpat_testing_secret")
    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire_pat)
    transport = TrackingTransport(lambda request: _catalog_response("anthropic/wide"))
    monkeypatch.setattr("ddev.ai.runtime.preflight.GatewayConnection", partial(GatewayConnection, transport=transport))
    events = RunEvents()
    questions = _record_dd_auth_questions(events)
    if answer is not None:
        events.respond(DdAuthMissing.answered_by(AsyncMock(return_value=answer)))
    resources = RunResources(
        registry, FileAccessPolicy(tmp_path, "demo"), {"writer": _agent(registry, "wide")}, events, run_root=tmp_path
    )
    routes: list = []
    try:
        if answer in (None, DdAuthAction.CANCEL):
            with pytest.raises(asyncio.CancelledError):
                await resources.prepare(routes.append)
            assert routes == []
            assert questions == [DdAuthMissing()]
            acquire_pat.assert_not_awaited()
            return
        selection, _ = await resources.prepare(routes.append)
    finally:
        await resources.close()

    assert [question.fallback_unavailable for question in questions] == [None]
    route = selection.route
    if answer is DdAuthAction.USE_API_KEY:
        assert route.effective is Route.DIRECT
        assert "dd-auth was not found on PATH" in route.describe()
        assert "The run uses your API key instead" in route.describe()
        acquire_pat.assert_not_awaited()
    else:
        assert route.effective is Route.AI_GATEWAY
        assert route.fallback_reason is None
        acquire_pat.assert_awaited_once()


@pytest.mark.parametrize(
    ("key", "direct_binding", "reason"),
    [
        (None, True, "No direct credential is configured for anthropic."),
        ("direct-secret", False, "no 'direct' binding"),
    ],
    ids=["no-key", "no-direct-binding"],
)
async def test_missing_dd_auth_offers_the_api_key_only_when_direct_can_run_every_model(
    tmp_path, monkeypatch, key, direct_binding, reason
):
    registry = _gateway_registry(key, _dd_auth_catalog(tmp_path, direct_binding=direct_binding))
    _stub_dd_auth(monkeypatch, available=False)
    events = RunEvents()
    questions = _record_dd_auth_questions(events)
    events.respond(DdAuthMissing.answered_by(AsyncMock(return_value=DdAuthAction.CANCEL)))
    resources = RunResources(
        registry, FileAccessPolicy(tmp_path, "demo"), {"writer": _agent(registry, "wide")}, events, run_root=tmp_path
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await resources.prepare(Mock())
    finally:
        await resources.close()

    (unavailable,) = [question.fallback_unavailable for question in questions]
    assert unavailable is not None and reason in unavailable


def _orchestrator(
    tmp_path: Path,
    transport: TrackingTransport,
    monkeypatch,
    *,
    has_direct_key: bool = True,
    has_dd_auth: bool = True,
    use_ai_gateway: bool = True,
    flow: ResolvedFlow | None = None,
    resume: bool = False,
    events: RunEvents | None = None,
    dd_auth_answer: DdAuthAction | None = None,
    max_timeout: str | None = None,
    catalog: Path | None = None,
) -> PhaseOrchestrator:
    _stub_dd_auth(monkeypatch, available=has_dd_auth)
    if dd_auth_answer is not None:
        events = events if events is not None else RunEvents()
        events.respond(DdAuthMissing.answered_by(AsyncMock(return_value=dd_auth_answer)))
    monkeypatch.setattr("ddev.ai.runtime.preflight.GatewayConnection", partial(GatewayConnection, transport=transport))
    monkeypatch.setattr("ddev.ai.runtime.preflight.DirectConnection", partial(DirectConnection, transport=transport))
    config = SimpleNamespace(
        anthropic_api_key="direct-secret" if has_direct_key else None,
        use_ai_gateway=use_ai_gateway,
        models_catalog=catalog,
    )
    registry = build_agent_provider_registry(config)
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
    resume_config = None
    if resume:
        core = tmp_path / "core"
        core.mkdir(exist_ok=True)
        for name, agent in flow.agents.items():
            meta = {"type": "agent", "name": name, **agent.model_dump(exclude={"system_prompt"}, exclude_none=True)}
            (core / f"{name}.md").write_text(f"---\n{yaml.safe_dump(meta)}---\n{agent.system_prompt or 'Agent'}\n")
        docs = [
            {"type": "phase", "config": phase.model_dump(mode="json", exclude_defaults=True, exclude_none=True)}
            for phase in flow.phases.values()
        ]
        docs.append(
            {"type": "flow", "config": {"name": flow.name, "flow": [entry.model_dump() for entry in flow.flow]}}
        )
        (core / "flow.yaml").write_text(yaml.safe_dump(docs))
        engine = ConfigurationEngine(core, [], phases, provider_registry=registry)
        resume_config = engine.resolve_resume(flow.name, tmp_path, config)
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
        resume=resume_config,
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
    transport = TrackingTransport(
        Mock(side_effect=AssertionError("Preflight should fail before requesting the catalog"))
    )
    events = RunEvents()
    failures: list[PreflightFailed] = []

    async def collect(notice: PreflightFailed) -> None:
        failures.append(notice)

    events.subscribe(PreflightFailed, collect)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch, flow=flow, catalog=catalog, events=events)
    checkpoint = tmp_path / "checkpoints.yaml"
    checkpoint.write_text("existing run")

    with pytest.raises(RunAbortError, match=r"Agent 'later'.*no 'ai-gateway' binding") as caught:
        await orchestrator.run_async()

    assert [failure.message for failure in failures] == [str(caught.value)]
    assert "on_initialize" not in str(caught.value)
    assert checkpoint.read_text() == "existing run"
    assert not (tmp_path / "phase").exists()


def _catalog_response(*models: str) -> httpx2.Response:
    return httpx2.Response(200, json={"data": [{"id": model} for model in models]})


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
    catalog_requests = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            assert not bodies
            assert request.url.path == "/ai/v1/models"
            assert request.headers["authorization"] == "Bearer ddpat_testing_secret"
            catalog_requests.append(request.url)
            return _catalog_response("anthropic/wide", "anthropic/plain")
        assert request.method == "POST"
        assert request.url == "https://ai-gateway.datadoghq.com/ai/v1/messages"
        assert request.headers["ml-app-id"] == "togo"
        assert request.headers["authorization"] == "Bearer ddpat_testing_secret"
        assert "x-api-key" not in request.headers
        body = json.loads(request.content)
        bodies.append((body, request.headers["anthropic-beta"]))
        return next(replies)

    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch, has_direct_key=False, flow=flow, catalog=catalog)
    await orchestrator.run_async()

    assert len(catalog_requests) == 1
    requests, beta_headers = zip(*bodies, strict=True)
    initial, continued, tool_result, compact, after_compact, _, plain, _ = requests
    assert all(body["stream"] for body in requests)
    assert [body["model"] for body in requests] == ["anthropic/wide"] * 6 + ["anthropic/plain"] * 2
    expected_flags = ["feature-a", "shared"]
    assert [[flag.strip() for flag in header.split(",")] for header in beta_headers] == [
        [*expected_flags, "context-1m-2025-08-07"],
    ] * 6 + [expected_flags] * 2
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
    assert start["model_selection"]["model"]["bindings"]["ai-gateway"]["model"] == "anthropic/wide"
    assert start["route"]["effective"] == "ai-gateway"
    research = next(record for record in records if record["event"] == "agent_response")
    assert research["web_searches"] == [{"query": "demo metrics", "result_count": 1, "error": None}]
    assert research["web_fetches"] == [{"url": url, "retrieved_at": fetched["retrieved_at"], "error": None}]
    assert research["web_citations"] == [{"url": url, "title": "Metrics", "cited_text": "Requests"}]
    assert CheckpointManager(tmp_path / "checkpoints.yaml").successful_phases() == {"write", "plain"}


@pytest.mark.parametrize("has_dd_auth", [True, False], ids=["gateway", "direct-fallback"])
async def test_phase_keeps_startup_route_and_model_across_credential_refresh(tmp_path, monkeypatch, has_dd_auth):
    methods = []
    wire_id = "anthropic/claude-haiku-4-5-20251001"
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(gateway_auth, "time", SimpleNamespace(time=lambda: clock.now))

    def handle(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        if request.method == "GET":
            assert has_dd_auth
            assert request.headers["authorization"] == "Bearer ddpat_testing_secret"
            clock.now += gateway_auth.TOKEN_USE_WINDOW
            return _catalog_response(wire_id)
        expected_model = wire_id if has_dd_auth else "claude-haiku-4-5"
        expected_token = "ddpat_refreshed" if has_dd_auth else "direct-secret"
        body = json.loads(request.content)
        assert body["stream"]
        assert body["model"] == expected_model
        assert request.headers["authorization"] == f"Bearer {expected_token}"
        return _stream_message(_message(wire_id.removeprefix("anthropic/")))

    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(
        tmp_path,
        transport,
        monkeypatch,
        has_direct_key=not has_dd_auth,
        has_dd_auth=has_dd_auth,
        dd_auth_answer=None if has_dd_auth else DdAuthAction.USE_API_KEY,
    )
    acquire_pat = AsyncMock(side_effect=["ddpat_testing_secret", "ddpat_refreshed"])
    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire_pat)
    await orchestrator.run_async()

    assert "POST" in methods
    assert methods.count("GET") == int(has_dd_auth)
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
    monkeypatch.setattr("ddev.ai.runtime.preflight.GatewayTokenProducer", lambda _events: producer)
    message = _message("claude-haiku-4-5-20251001")

    def handle(request: httpx2.Request) -> httpx2.Response:
        nonlocal completed_checkpoint
        if request.method == "GET":
            return _catalog_response("anthropic/claude-haiku-4-5-20251001")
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
    ("failure", "catalog_attempts"),
    [(403, 1), (502, 3), (httpx2.ConnectError, 3), (httpx2.ReadTimeout, 3)],
)
async def test_gateway_catalog_failure_warns_and_starts_phases(
    tmp_path, monkeypatch, caplog, failure, catalog_attempts
):
    wire_id = "anthropic/claude-haiku-4-5-20251001"
    catalog_requests = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            catalog_requests.append(request.url)
            if isinstance(failure, int):
                return httpx2.Response(failure, text="private gateway diagnostic")
            raise failure("private gateway diagnostic")
        assert json.loads(request.content)["model"] == wire_id
        return _stream_message(_message(wire_id.removeprefix("anthropic/")))

    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch)
    monkeypatch.setattr("ddev.ai.runtime.gateway_transport.sleep", AsyncMock())
    await orchestrator.run_async()

    assert "preflight could not check model availability. Continuing." in caplog.text
    assert "private gateway diagnostic" not in caplog.text
    assert len(catalog_requests) == catalog_attempts
    assert CheckpointManager(tmp_path / "checkpoints.yaml").successful_phases() == {"run"}


async def test_catalog_reauthentication_can_outlast_network_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    network_timeout = 0.01
    monkeypatch.setattr("ddev.ai.runtime.gateway_catalog.CATALOG_TIMEOUT", network_timeout)
    sleep = AsyncMock()
    monkeypatch.setattr("ddev.ai.runtime.gateway_transport.sleep", sleep)
    handle = Mock(
        side_effect=[
            httpx2.Response(401),
            httpx2.Response(429, headers={"Retry-After": "60"}),
            _catalog_response("anthropic/claude-haiku-4-5-20251001"),
        ]
    )
    transport = TrackingTransport(handle)
    _stub_dd_auth(monkeypatch)
    monkeypatch.setattr("ddev.ai.runtime.preflight.GatewayConnection", partial(GatewayConnection, transport=transport))

    async def acquire(_: str, *, rejected_pat: str | None, **kwargs: object) -> str:
        if rejected_pat is None:
            return "ddpat_testing_secret"
        await asyncio.sleep(2 * network_timeout)
        return "ddpat_replacement"

    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire)
    registry = _gateway_registry()
    resources = RunResources(
        registry,
        FileAccessPolicy(tmp_path, "demo"),
        {"writer": _agent(registry, "haiku")},
        RunEvents(),
        run_root=tmp_path,
    )
    try:
        _, preflight = await resources.prepare(lambda _: None)
    finally:
        await resources.close()

    assert preflight is not None and preflight.warning is None
    sleep.assert_awaited_once_with(1.0)


async def test_cancelled_catalog_credential_refresh_preserves_previous_checkpoint(tmp_path, monkeypatch):
    checkpoint = tmp_path / "checkpoints.yaml"
    checkpoint.write_text("previous run")
    events = RunEvents()
    events.respond(GatewayLoginFailed.answered_by(AsyncMock(return_value=LoginAction.CANCEL)))
    methods = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        return httpx2.Response(401)

    orchestrator = _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch, events=events)
    acquire = AsyncMock(side_effect=["ddpat_testing_secret", dd_auth.DdAuthNoBrowserError()])
    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", acquire)

    with pytest.raises(CredentialRefreshError) as caught:
        await orchestrator.run_async()

    assert caught.value.login_cancelled
    assert "choose the same action as before (Launch or Resume)" in str(caught.value)
    assert checkpoint.read_text() == "previous run"
    assert methods == ["GET"]


async def test_startup_login_failure_guides_user_to_retry_original_action(tmp_path, monkeypatch):
    handle = AsyncMock()
    events = RunEvents()
    events.respond(GatewayLoginFailed.answered_by(AsyncMock(return_value=LoginAction.CANCEL)))
    orchestrator = _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch, events=events)
    monkeypatch.setattr(dd_auth, "acquire_datadog_pat", AsyncMock(side_effect=dd_auth.DdAuthNoBrowserError()))

    with pytest.raises(CredentialRefreshError) as caught:
        await orchestrator.run_async()

    assert caught.value.login_cancelled
    assert "Run dd-auth -- true in a terminal" in str(caught.value)
    assert "choose the same action as before (Launch or Resume)" in str(caught.value)
    assert not (tmp_path / "checkpoints.yaml").exists()
    handle.assert_not_awaited()


async def test_gateway_preflight_rejects_an_unadvertised_later_model_without_changing_run_state(tmp_path, monkeypatch):
    registry = _gateway_registry()
    flow = ResolvedFlow(
        name="demo",
        agents={"writer": _agent(registry, "sonnet"), "reader": _agent(registry, "haiku")},
        flow=[FlowEntry(phase="read"), FlowEntry(phase="write", dependencies=["read"])],
        phases={
            "write": PhaseConfig(name="write", agent="writer", tasks=[TaskConfig(name="write", prompt="Write")]),
            "read": PhaseConfig(name="read", agent="reader", tasks=[TaskConfig(name="read", prompt="Read")]),
        },
        variables={},
    )
    checkpoint = tmp_path / "checkpoints.yaml"
    checkpoint.write_text("previous run")

    async def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        acquire.assert_awaited_once()
        return _catalog_response("anthropic/claude-haiku-4-5-20251001", "claude-sonnet-5")

    gateway = AsyncMock(side_effect=handle)
    orchestrator = _orchestrator(tmp_path, TrackingTransport(gateway), monkeypatch, flow=flow)
    acquire = _stub_dd_auth(monkeypatch)

    with pytest.raises(RunAbortError, match=r"does not advertise.*'writer' \(anthropic/claude-sonnet-5\)"):
        await orchestrator.run_async()

    gateway.assert_awaited_once()
    assert checkpoint.read_text() == "previous run"
    assert not (tmp_path / "phase").exists()


@pytest.mark.parametrize(
    ("has_dd_auth", "error_type"),
    [(True, CredentialRefreshError), (False, SavedSelectionError)],
    ids=["missing-pat", "missing-executable"],
)
async def test_saved_gateway_resume_reports_credential_recovery(tmp_path: Path, monkeypatch, has_dd_auth, error_type):
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return _catalog_response("anthropic/claude-haiku-4-5-20251001")
        return _stream_message(_message(json.loads(request.content)["model"]))

    await _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch).run_async()
    selection_path = tmp_path / MODEL_SELECTION_NAME
    saved_selection = selection_path.read_bytes()
    (tmp_path / "checkpoints.yaml").unlink()
    unexpected_request = Mock(
        side_effect=AssertionError("Startup login should fail before requesting the Gateway catalog")
    )
    orchestrator = _orchestrator(
        tmp_path, TrackingTransport(unexpected_request), monkeypatch, resume=True, has_dd_auth=has_dd_auth
    )
    if has_dd_auth:
        monkeypatch.setattr(dd_auth, "acquire_datadog_pat", AsyncMock(side_effect=dd_auth.DdAuthMissingPatError()))

    with pytest.raises(error_type) as caught:
        await orchestrator.run_async()

    if isinstance(caught.value, CredentialRefreshError):
        assert caught.value.cause is RefreshFailureCause.PAT_MISSING
        assert not caught.value.login_cancelled
    else:
        message = str(caught.value)
        assert "The saved route is AI Gateway." in message
        assert "Install dd-auth to resume this run." in message
        assert "choose Launch to start a new run." in message
    unexpected_request.assert_not_called()
    assert selection_path.read_bytes() == saved_selection


@pytest.mark.parametrize("drift", ["wire-and-limits", "missing-header", "catalog-entry-removed"])
async def test_resume_uses_saved_binding_after_catalog_changes(tmp_path, monkeypatch, caplog, drift):
    caplog.set_level("INFO")
    catalog = tmp_path / "catalog.yaml"
    entry = {
        "provider": "anthropic",
        "context_window": 1_000_000,
        "max_input_tokens": 999_000,
        "max_output_tokens": 10_000,
        "bindings": {
            "direct": {
                "protocol": "anthropic-messages",
                "model": "saved-wire",
                "headers": {"Anthropic-Beta": "old-flag-a", "anthropic-beta": "old-flag-b"},
            },
        },
    }
    models = {"wide": entry}
    catalog.write_text(yaml.safe_dump({"models": models, "aliases": {"selected": "wide"}}))

    def flow(max_tokens: int) -> ResolvedFlow:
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
        assert {"old-flag-a", "old-flag-b"} <= {flag.strip() for flag in request.headers["anthropic-beta"].split(",")}
        return _stream_message(_message("saved-wire"))

    await _orchestrator(
        tmp_path,
        TrackingTransport(launch),
        monkeypatch,
        has_dd_auth=False,
        dd_auth_answer=DdAuthAction.USE_API_KEY,
        flow=flow(2048),
        catalog=catalog,
    ).run_async()
    path = tmp_path / MODEL_SELECTION_NAME
    previous = path.read_bytes()
    selection = json.loads(previous)
    assert selection["route"]["effective"] == "direct"
    writer = selection["agents"]["writer"]
    assert writer["requested"] == "selected"
    assert writer["canonical"] == "wide"
    assert writer["model"]["context_window"] == 1_000_000
    assert writer["model"]["max_input_tokens"] == 999_000
    assert writer["model"]["max_output_tokens"] == 10_000
    assert writer["model"]["bindings"]["direct"]["model"] == "saved-wire"
    assert writer["header_names"] == ["anthropic-beta"]
    assert writer["max_tokens"] == 2048
    assert b"direct-secret" not in previous
    assert b"old-flag-" not in previous

    (tmp_path / "checkpoints.yaml").unlink()
    models["replacement"] = {
        "provider": "anthropic",
        "context_window": 200_000,
        "bindings": {"direct": {"protocol": "anthropic-messages", "model": "replacement-wire"}},
    }
    binding = entry["bindings"]["direct"]
    binding["model"] = "new-wire"
    binding["headers"] = {"X-New": "new-value"}
    entry["context_window"] = 2_000_000
    if drift == "wire-and-limits":
        binding["headers"].update({"Anthropic-Beta": "current-flag-a", "anthropic-beta": "current-flag-b"})
    if drift == "catalog-entry-removed":
        del models["wide"]
    catalog.write_text(yaml.safe_dump({"models": models, "aliases": {"selected": "replacement"}}))
    seen = []

    def resume_request(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "api.anthropic.com"
        flags = {flag.strip() for flag in request.headers.get("anthropic-beta", "").split(",")}
        assert not {"old-flag-a", "old-flag-b"} & flags
        if drift == "wire-and-limits":
            assert {"current-flag-a", "current-flag-b"} <= flags
        assert "x-new" not in request.headers
        body = json.loads(request.content)
        seen.append((body["model"], body["max_tokens"]))
        return _stream_message(_message("saved-wire"))

    caplog.clear()
    await _orchestrator(
        tmp_path, TrackingTransport(resume_request), monkeypatch, flow=flow(4096), catalog=catalog, resume=True
    ).run_async()
    assert seen and set(seen) == {("saved-wire", 2048)}
    assert path.read_bytes() == previous
    assert "now resolves to 'replacement'" in caplog.text
    assert "the flow's max_tokens changed" in caplog.text
    assert "Model selection: writer: selected → wide · saved-wire" in caplog.text
    if drift == "catalog-entry-removed":
        assert "'wide' is no longer in the catalog" in caplog.text
    else:
        assert "catalog context_window changed" in caplog.text
        assert "catalog wire model changed to 'new-wire'" in caplog.text
    if drift != "wire-and-limits":
        assert "saved headers unavailable: anthropic-beta" in caplog.text


async def test_cancelled_dd_auth_question_leaves_run_state_untouched(tmp_path, monkeypatch):
    handle = Mock(side_effect=AssertionError("A cancelled preflight must not reach the Gateway"))
    orchestrator = _orchestrator(
        tmp_path,
        TrackingTransport(handle),
        monkeypatch,
        has_dd_auth=False,
        dd_auth_answer=DdAuthAction.CANCEL,
    )

    with pytest.raises(asyncio.CancelledError):
        await orchestrator.run_async()

    handle.assert_not_called()
    assert not (tmp_path / "checkpoints.yaml").exists()
    assert not (tmp_path / "phase").exists()


async def test_resumed_api_key_run_keeps_the_direct_route_without_asking(tmp_path, monkeypatch):
    requests = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return _catalog_response("anthropic/claude-haiku-4-5-20251001")
        requests.append((request.url.host, request.headers.get("authorization")))
        return _stream_message(_message(json.loads(request.content)["model"]))

    await _orchestrator(
        tmp_path,
        TrackingTransport(handle),
        monkeypatch,
        has_dd_auth=False,
        dd_auth_answer=DdAuthAction.USE_API_KEY,
    ).run_async()
    assert requests and set(requests) == {("api.anthropic.com", "Bearer direct-secret")}
    selection = json.loads((tmp_path / MODEL_SELECTION_NAME).read_bytes())
    assert selection["route"]["effective"] == "direct"
    assert selection["route"]["fallback_reason"] == API_KEY_FALLBACK

    (tmp_path / "checkpoints.yaml").unlink()
    requests.clear()
    await _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch, has_dd_auth=False, resume=True).run_async()

    assert requests and set(requests) == {("api.anthropic.com", "Bearer direct-secret")}


async def test_resume_saves_new_agent_before_its_first_request(tmp_path, monkeypatch, caplog):
    catalog = tmp_path / "catalog.yaml"
    models = {
        name: {
            "provider": "anthropic",
            "context_window": 200_000,
            "bindings": {"ai-gateway": {"protocol": "anthropic-messages", "model": f"anthropic/{name}"}},
        }
        for name in ("original", "additional")
    }

    def flow(selected: str, *, include_new: bool) -> ResolvedFlow:
        catalog.write_text(yaml.safe_dump({"models": models, "aliases": {"selected": selected}}))
        registry = _gateway_registry(catalog=catalog)
        agents = {"writer": _agent(registry, "original")}
        if include_new:
            agents["reviewer"] = _agent(registry, "selected")
        return ResolvedFlow(
            name="demo",
            agents=agents,
            flow=[FlowEntry(phase=name) for name in agents],
            phases={
                name: PhaseConfig(name=name, agent=name, tasks=[TaskConfig(name="task", prompt="Run")])
                for name in agents
            },
            variables={},
        )

    path = tmp_path / MODEL_SELECTION_NAME
    requests = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return _catalog_response("anthropic/original", "anthropic/additional")
        wire_model = json.loads(request.content)["model"]
        requests.append(wire_model)
        if wire_model == "anthropic/additional":
            assert json.loads(path.read_bytes())["agents"]["reviewer"]["canonical"] == "additional"
        return _stream_message(_message(wire_model))

    def run(selected: str, *, resume: bool) -> PhaseOrchestrator:
        return _orchestrator(
            tmp_path,
            TrackingTransport(handle),
            monkeypatch,
            flow=flow(selected, include_new=resume),
            catalog=catalog,
            resume=resume,
        )

    await run("additional", resume=False).run_async()
    original = json.loads(path.read_bytes())
    checkpoint = tmp_path / "checkpoints.yaml"
    writer_checkpoint = CheckpointManager(checkpoint).read()["writer"]

    requests.clear()
    await run("additional", resume=True).run_async()
    assert requests and set(requests) == {"anthropic/additional"}
    assert "reviewer: no saved model selection" in caplog.text
    extended = path.read_bytes()
    previous = json.loads(extended)
    previous["agents"].pop("reviewer")
    assert previous == original

    checkpoint.unlink()
    CheckpointManager(checkpoint).write_phase_checkpoint("writer", writer_checkpoint)
    requests.clear()
    await run("original", resume=True).run_async()
    assert requests and set(requests) == {"anthropic/additional"}
    assert path.read_bytes() == extended


async def test_resume_validates_new_gateway_only_agent_on_saved_route(tmp_path, monkeypatch):
    catalog = tmp_path / "catalog.yaml"
    model = "anthropic/gateway-only"
    catalog.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "gateway-only": {
                        "provider": "anthropic",
                        "context_window": 200_000,
                        "bindings": {"ai-gateway": {"protocol": "anthropic-messages", "model": model}},
                    }
                }
            }
        )
    )
    agent = _agent(_gateway_registry(catalog=catalog), "gateway-only")

    def flow(*agents: str) -> ResolvedFlow:
        return ResolvedFlow(
            name="demo",
            agents=dict.fromkeys(agents, agent),
            flow=[FlowEntry(phase=name) for name in agents],
            phases={
                name: PhaseConfig(name=name, agent=name, tasks=[TaskConfig(name="task", prompt="Run")])
                for name in agents
            },
            variables={},
        )

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "ai-gateway.datadoghq.com"
        if request.method == "GET":
            return _catalog_response(model)
        assert json.loads(request.content)["model"] == model
        return _stream_message(_message(model))

    await _orchestrator(
        tmp_path, TrackingTransport(handle), monkeypatch, catalog=catalog, flow=flow("writer")
    ).run_async()
    await _orchestrator(
        tmp_path,
        TrackingTransport(handle),
        monkeypatch,
        catalog=catalog,
        flow=flow("writer", "reviewer"),
        resume=True,
        use_ai_gateway=False,
    ).run_async()
    assert CheckpointManager(tmp_path / "checkpoints.yaml").successful_phases() == {"writer", "reviewer"}


async def test_legacy_resume_warns_before_saving_current_selection(tmp_path, monkeypatch, caplog):
    path = tmp_path / MODEL_SELECTION_NAME

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert "original models for this run are unknown" in caplog.text
        if request.method == "GET":
            assert not path.exists()
            return _catalog_response("anthropic/claude-haiku-4-5-20251001")
        assert json.loads(path.read_bytes())["agents"]["writer"]["requested"] == "haiku"
        return _stream_message(_message(json.loads(request.content)["model"]))

    await _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch, resume=True).run_async()


@pytest.mark.parametrize(
    ("saved", "delisted_agent"),
    [(False, "reader"), (False, "writer"), (True, "reader"), (True, "writer")],
    ids=["legacy-completed", "legacy-pending", "saved-completed", "saved-pending"],
)
async def test_resume_checks_gateway_model_availability(tmp_path: Path, monkeypatch, saved, delisted_agent):
    registry = _gateway_registry()
    flow = ResolvedFlow(
        name="demo",
        agents={"reader": _agent(registry, "haiku"), "writer": _agent(registry, "sonnet")},
        flow=[FlowEntry(phase="read"), FlowEntry(phase="write", dependencies=["read"])],
        phases={
            "read": PhaseConfig(name="read", agent="reader", tasks=[TaskConfig(name="read", prompt="Read")]),
            "write": PhaseConfig(name="write", agent="writer", tasks=[TaskConfig(name="write", prompt="Write")]),
        },
        variables={},
    )
    model_ids = {"reader": "anthropic/claude-haiku-4-5-20251001", "writer": "anthropic/claude-sonnet-5"}
    selection_path = tmp_path / MODEL_SELECTION_NAME
    if saved:

        def launch(request: httpx2.Request) -> httpx2.Response:
            if request.method == "GET":
                return _catalog_response(*model_ids.values())
            return _stream_message(_message(json.loads(request.content)["model"]))

        await _orchestrator(tmp_path, TrackingTransport(launch), monkeypatch, flow=flow).run_async()
        saved_selection = selection_path.read_bytes()
        (tmp_path / "checkpoints.yaml").unlink()
    else:
        saved_selection = None
    checkpoints = CheckpointManager(tmp_path / "checkpoints.yaml")
    original = make_success_checkpoint()
    checkpoints.write_phase_checkpoint("read", original)
    pending_id = model_ids["writer"]
    advertised_ids = [model for agent, model in model_ids.items() if agent != delisted_agent]
    methods = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        if request.method == "GET":
            return _catalog_response(*advertised_ids)
        assert json.loads(request.content)["model"] == pending_id
        return _stream_message(_message("claude-sonnet-5"))

    orchestrator = _orchestrator(tmp_path, TrackingTransport(handle), monkeypatch, flow=flow, resume=True)

    if delisted_agent == "reader":
        await orchestrator.run_async()
        assert checkpoints.successful_phases() == {"read", "write"}
        assert methods[0] == "GET" and methods.count("GET") == 1
        assert selection_path.is_file()
    else:
        error = SavedSelectionError if saved else RunAbortError
        reason = "no longer available" if saved else "does not advertise"
        with pytest.raises(error, match=rf"{reason}.*'{delisted_agent}'"):
            await orchestrator.run_async()
        assert checkpoints.successful_phases() == {"read"}
        assert methods == ["GET"]
    if saved:
        assert selection_path.read_bytes() == saved_selection
    assert checkpoints.read()["read"] == original


@pytest.mark.parametrize("cancel_at", ["acquisition", "catalog"])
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
    run = asyncio.create_task(orchestrator.run_async())
    async with asyncio.timeout(1):
        await started.wait()
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run

    assert checkpoint.read_text() == "previous run"
    if cancel_at == "acquisition":
        assert "choose the same action as before (Launch or Resume)" in caplog.text
        handle.assert_not_awaited()
    else:
        assert transport.closed


async def test_gateway_login_does_not_extend_run_timeout(tmp_path, monkeypatch):
    prompt_open = asyncio.Event()
    prompt_closed = asyncio.Event()
    now = 0.0

    def startup_check(request: httpx2.Request) -> httpx2.Response:
        nonlocal now
        assert request.method == "GET"
        now += gateway_auth.TOKEN_USE_WINDOW
        return _catalog_response("anthropic/claude-haiku-4-5-20251001")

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
        if request.method == "GET":
            return _catalog_response("anthropic/claude-haiku-4-5-20251001")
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
        requests.append(request.method)
        if request.method == "GET":
            return _catalog_response(f"anthropic/{model}")
        return httpx2.Response(200, stream=InterruptedStream(), headers={"content-type": "text/event-stream"})

    transport = TrackingTransport(handle)
    orchestrator = _orchestrator(tmp_path, transport, monkeypatch)
    with pytest.raises(httpx2.ReadError, match="connection interrupted"):
        await orchestrator.run_async()

    assert requests == ["GET", "POST"]
    assert transport.closed
