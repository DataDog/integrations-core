# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from ddev.ai.agent.anthropic_provider import DEFAULT_MODEL
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.engine import ConfigurationEngine
from ddev.ai.config.errors import ConfigError
from ddev.ai.constants import CORE_PHASES_DIR, CORE_PHASES_PACKAGE
from ddev.ai.phases.base import Phase, PhaseOutcome
from ddev.ai.phases.messages import PhaseFailedMessage, PhaseTrigger
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.checkpoints import CheckpointManager, CheckpointStatus
from ddev.ai.runtime.notices import RunErrored
from ddev.ai.runtime.orchestrator import PhaseOrchestrator, RunOutcomeStatus
from ddev.ai.runtime.run_paths import RunPaths
from ddev.ai.runtime.tokens import DirectTokenProducer
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.event_bus.exceptions import FatalProcessingError, HookName, OrchestratorHookError

from .helpers import make_checkpoint


def write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture
def file_access_policy(tmp_path) -> FileAccessPolicy:
    return FileAccessPolicy(write_root=tmp_path, integration_name="my_integration")


@pytest.fixture
def provider_registry() -> AgentProviderRegistry:
    registry = AgentProviderRegistry(make_direct_tokens=lambda: DirectTokenProducer({"anthropic": lambda: "test"}))
    provider = MagicMock()
    provider.default_model.return_value = DEFAULT_MODEL
    provider.supported_models.return_value = frozenset({DEFAULT_MODEL})
    provider.for_run.return_value = provider
    provider.close = AsyncMock()
    registry.register("anthropic", provider)
    return registry


@pytest.fixture
def core_dir(tmp_path) -> Path:
    """A core config dir with a 'writer' agent and a two-phase 'demo' flow ('a' root, 'b' after 'a')."""
    core = tmp_path / "core"
    write(core / "agents" / "writer.md", "---\ntype: agent\nname: writer\nmodel: sonnet\n---\nsystem prompt")
    write(
        core / "demo.yaml",
        "- type: phase\n  config:\n    name: a\n    agent: writer\n"
        "    tasks:\n      - name: task_a\n        prompt: task a\n"
        "- type: phase\n  config:\n    name: b\n    agent: writer\n"
        "    tasks:\n      - name: task_b\n        prompt: task b\n"
        "- type: flow\n  config:\n    name: demo\n"
        "    flow:\n      - phase: a\n      - phase: b\n        dependencies: [a]\n",
    )
    return core


@pytest.fixture
def make_orchestrator(file_access_policy, provider_registry, tmp_path):
    """Composition root: build a registry, discover core phases, build the engine, build the orchestrator.

    Pass ``core_dir`` to point the engine at a config fixture and ``flow_name`` to select the flow.
    Any constructor kwarg can be overridden. The built ``PhaseRegistry`` is returned alongside so
    tests can register extra phase classes before ``on_initialize``.
    """

    def _make(
        core_dir: Path | None = None,
        flow_name: str = "demo",
        register_phases: dict[str, type[Phase]] | None = None,
        **overrides: Any,
    ) -> tuple[PhaseOrchestrator, PhaseRegistry, ConfigurationEngine]:
        registry = PhaseRegistry()
        registry.register_from(CORE_PHASES_DIR, CORE_PHASES_PACKAGE)
        for name, cls in (register_phases or {}).items():
            registry.register(name, cls)
        engine = ConfigurationEngine(
            core_dir=core_dir if core_dir is not None else tmp_path,
            user_dirs=[],
            phase_registry=registry,
            provider_registry=provider_registry,
        )
        resolved = engine.get_flow(flow_name)
        resume = None
        if overrides.pop("resume", False):
            resume = engine.resolve_resume(
                flow_name,
                RunPaths(tmp_path / "run").model_selection_file,
                SimpleNamespace(anthropic_api_key="test", use_ai_gateway=False, models_catalog=None),
            )
        kwargs: dict[str, Any] = {
            "resume": resume,
            "resolved_flow": resolved,
            "phase_registry": registry,
            "run_paths": RunPaths(tmp_path / "run"),
            "runtime_variables": {},
            "provider_registry": provider_registry,
            "file_access_policy": file_access_policy,
            "events": RunEvents(),
            **overrides,
        }
        return PhaseOrchestrator(**kwargs), registry, engine

    return _make


# ---------------------------------------------------------------------------
# PhaseOrchestrator.on_message_received
# ---------------------------------------------------------------------------


async def test_on_message_received_ignores_other_messages(core_dir, make_orchestrator):
    orchestrator, _, _ = make_orchestrator(core_dir)
    await orchestrator.on_message_received(PhaseTrigger(id="start", phase_id=None))
    await orchestrator.on_message_received(PhaseTrigger(id="f1", phase_id="p1"))


async def test_on_message_received_notifies_run_of_phase_failure(core_dir, make_orchestrator):
    events = RunEvents()
    received: list[RunErrored] = []

    async def record(notice: RunErrored) -> None:
        received.append(notice)

    events.subscribe(RunErrored, record)
    orchestrator, _, _ = make_orchestrator(core_dir, events=events)
    msg = PhaseFailedMessage(id="f1", phase_id="p1", error=RuntimeError("something broke"))

    await orchestrator.on_message_received(msg)

    assert len(received) == 1


async def test_on_error_does_not_attribute_orchestrator_failure_to_a_phase(core_dir, make_orchestrator):
    events = RunEvents()
    received: list[RunErrored] = []

    async def record(notice: RunErrored) -> None:
        received.append(notice)

    events.subscribe(RunErrored, record)
    orchestrator, _, _ = make_orchestrator(core_dir, events=events)
    original_error = RuntimeError("scheduler broke")
    wrapped = OrchestratorHookError(HookName.ON_INITIALIZE, original_error)

    with pytest.raises(FatalProcessingError):
        await orchestrator.on_error(wrapped)

    assert received == []


# ---------------------------------------------------------------------------
# PhaseOrchestrator.on_initialize
# ---------------------------------------------------------------------------


def test_max_timeout_comes_from_runtime_variables(core_dir: Path, make_orchestrator: Any):
    orchestrator, _, _ = make_orchestrator(core_dir, runtime_variables={"max_timeout": "120"})

    assert orchestrator._max_timeout == 120


async def test_on_initialize_registers_all_flow_phases(core_dir, make_orchestrator):
    orchestrator, _, _ = make_orchestrator(core_dir)
    await orchestrator.on_initialize()

    processors = orchestrator._subscribers.get(PhaseTrigger, [])
    assert {p.name for p in processors} == {"a", "b"}


async def test_on_initialize_wires_dependencies(core_dir, make_orchestrator):
    orchestrator, _, _ = make_orchestrator(core_dir)
    await orchestrator.on_initialize()

    processors = orchestrator._subscribers.get(PhaseTrigger, [])
    phases_by_name = {p.name: p for p in processors}
    assert phases_by_name["a"]._remaining_dependencies == set()
    assert phases_by_name["b"]._remaining_dependencies == {"a"}


async def test_on_initialize_submits_initial_phase_trigger(core_dir, make_orchestrator):
    orchestrator, _, _ = make_orchestrator(core_dir)
    await orchestrator.on_initialize()

    assert not orchestrator._queue.empty()
    msg = orchestrator._queue.get_nowait()
    assert isinstance(msg, PhaseTrigger)
    assert msg.phase_id is None


# ---------------------------------------------------------------------------
# PhaseOrchestrator.on_finalize
# ---------------------------------------------------------------------------


async def test_on_finalize_no_failure_is_noop(core_dir, make_orchestrator):
    orchestrator, _, _ = make_orchestrator(core_dir)
    await orchestrator.on_finalize(None)  # must not raise


async def test_on_finalize_after_phase_failed_logs(core_dir, make_orchestrator, caplog):
    orchestrator, _, _ = make_orchestrator(core_dir)
    msg = PhaseFailedMessage(id="f1", phase_id="p1", error=RuntimeError("boom"))
    await orchestrator.on_message_received(msg)

    with caplog.at_level(logging.ERROR):
        await orchestrator.on_finalize(RuntimeError("boom"))  # must not raise

    assert any("Pipeline aborted" in r.message and "p1" in r.message and "boom" in r.message for r in caplog.records)


async def test_on_finalize_no_exception_no_log(core_dir, make_orchestrator, caplog):
    orchestrator, _, _ = make_orchestrator(core_dir)
    msg = PhaseFailedMessage(id="f1", phase_id="p1", error=RuntimeError("boom"))
    await orchestrator.on_message_received(msg)

    with caplog.at_level(logging.ERROR):
        await orchestrator.on_finalize(None)  # exception=None means clean exit — no log

    assert not any("Pipeline aborted" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# End-to-end run
# ---------------------------------------------------------------------------


def test_run_executes_phases_in_dependency_order(tmp_path, make_orchestrator):
    """Full pipeline success: 'a' then 'b' (b depends on a), both checkpointed, run() completes."""
    core = tmp_path / "ok_core"
    write(
        core / "f.yaml",
        "- type: phase\n  config:\n    name: a\n    class: RecordingPhase\n"
        "- type: phase\n  config:\n    name: b\n    class: RecordingPhase\n"
        "- type: flow\n  config:\n    name: demo\n"
        "    flow:\n      - phase: a\n      - phase: b\n        dependencies: [a]\n",
    )

    executed: list[str] = []

    class RecordingPhase(Phase):
        async def execute(self, context):
            executed.append(self._phase_id)
            return PhaseOutcome(memory_text=f"{self._phase_id} done")

    run_paths = RunPaths(tmp_path / "run")
    orchestrator, _, _ = make_orchestrator(
        core,
        grace_period=0.1,
        register_phases={"RecordingPhase": RecordingPhase},
        run_paths=run_paths,
    )

    orchestrator.run()  # must not raise

    assert executed == ["a", "b"]

    mgr = CheckpointManager(run_paths)
    checkpoints = mgr.read()
    assert checkpoints["a"].status == CheckpointStatus.SUCCESS
    assert checkpoints["b"].status == CheckpointStatus.SUCCESS


def test_run_raises_original_error_when_phase_fails(tmp_path, make_orchestrator):
    failing_core = tmp_path / "failing_core"
    write(
        failing_core / "agents" / "writer.md",
        "---\ntype: agent\nname: writer\nmodel: sonnet\n---\nsystem prompt",
    )
    write(
        failing_core / "f.yaml",
        "- type: phase\n  config:\n    name: failing\n    class: FailingPhase\n    agent: writer\n"
        "    tasks:\n      - name: t1\n        prompt: do it\n"
        "- type: flow\n  config:\n    name: demo\n    flow:\n      - phase: failing\n",
    )

    failure = RuntimeError("intentional failure")

    class FailingPhase(Phase):
        async def execute(self, context):
            raise failure

    orchestrator, _, _ = make_orchestrator(
        failing_core, grace_period=0.1, register_phases={"FailingPhase": FailingPhase}
    )

    with pytest.raises(RuntimeError) as caught:
        orchestrator.run()

    assert caught.value is failure
    assert orchestrator.failed_phase == "failing"


# ---------------------------------------------------------------------------
# PhaseOrchestrator.on_initialize — resume
# ---------------------------------------------------------------------------


@pytest.fixture
def linear_flow(tmp_path):
    """Three-phase linear flow: a -> b -> c."""
    write(tmp_path / "agents" / "writer.md", "---\ntype: agent\nname: writer\nmodel: sonnet\n---\nsystem prompt")
    write(
        tmp_path / "f.yaml",
        "- type: phase\n  config:\n    name: a\n    agent: writer\n"
        "    tasks:\n      - name: ta\n        prompt: a\n"
        "- type: phase\n  config:\n    name: b\n    agent: writer\n"
        "    tasks:\n      - name: tb\n        prompt: b\n"
        "- type: phase\n  config:\n    name: c\n    agent: writer\n"
        "    tasks:\n      - name: tc\n        prompt: c\n"
        "- type: flow\n  config:\n    name: demo\n"
        "    flow:\n      - phase: a\n      - phase: b\n        dependencies: [a]\n"
        "      - phase: c\n        dependencies: [b]\n",
    )
    return tmp_path


def _write_checkpoints(flow_dir: Path, statuses: dict[str, dict]) -> None:
    manager = CheckpointManager(RunPaths(flow_dir / "run"))
    for phase_id, data in statuses.items():
        manager.write_phase_checkpoint(phase_id, make_checkpoint(CheckpointStatus(data["status"]), data))


def _drain_trigger_phase_ids(orchestrator) -> list:
    ids = []
    while not orchestrator._queue.empty():
        msg = orchestrator._queue.get_nowait()
        if isinstance(msg, PhaseTrigger):
            ids.append(msg.phase_id)
    return ids


async def test_resume_skips_completed_phases(linear_flow, make_orchestrator):
    """With a,b succeeded, only c is registered to run."""
    _write_checkpoints(linear_flow, {"a": {"status": "success"}, "b": {"status": "success"}})
    orchestrator, _, _ = make_orchestrator(linear_flow, resume=True)
    await orchestrator.on_initialize()

    processors = orchestrator._subscribers.get(PhaseTrigger, [])
    assert {p.name for p in processors} == {"c"}


async def test_resume_marks_only_frontier_phase(linear_flow, make_orchestrator):
    """The first non-completed phase is the frontier; nothing else is."""
    _write_checkpoints(linear_flow, {"a": {"status": "success"}, "b": {"status": "success"}})
    orchestrator, _, _ = make_orchestrator(linear_flow, resume=True)
    await orchestrator.on_initialize()

    phases_by_name = {p.name: p for p in orchestrator._subscribers.get(PhaseTrigger, [])}
    assert phases_by_name["c"]._is_resume_frontier is True


async def test_resume_emits_triggers_for_completed_phases(linear_flow, make_orchestrator):
    """Completed phases get their completion triggers emitted so dependents unblock."""
    _write_checkpoints(linear_flow, {"a": {"status": "success"}, "b": {"status": "success"}})
    orchestrator, _, _ = make_orchestrator(linear_flow, resume=True)
    await orchestrator.on_initialize()

    ids = _drain_trigger_phase_ids(orchestrator)
    assert None in ids  # initial trigger
    assert {i for i in ids if i is not None} == {"a", "b"}


async def test_resume_dependency_closure_reruns_descendants_of_failure(linear_flow, make_orchestrator):
    """A succeeded phase whose ancestor failed is NOT skipped — it and its descendants re-run."""
    _write_checkpoints(
        linear_flow,
        {"a": {"status": "failed", "error": "boom"}, "b": {"status": "success"}, "c": {"status": "success"}},
    )
    orchestrator, _, _ = make_orchestrator(linear_flow, resume=True)
    await orchestrator.on_initialize()

    phases_by_name = {p.name: p for p in orchestrator._subscribers.get(PhaseTrigger, [])}
    assert set(phases_by_name) == {"a", "b", "c"}  # nothing skipped
    assert phases_by_name["a"]._is_resume_frontier is True
    assert phases_by_name["b"]._is_resume_frontier is False
    assert phases_by_name["c"]._is_resume_frontier is False


async def test_resume_with_no_checkpoints_frontier_is_root(linear_flow, make_orchestrator):
    """Ctrl+C before any checkpoint: all phases run, the root is the frontier."""
    orchestrator, _, _ = make_orchestrator(linear_flow, resume=True)
    await orchestrator.on_initialize()

    phases_by_name = {p.name: p for p in orchestrator._subscribers.get(PhaseTrigger, [])}
    assert set(phases_by_name) == {"a", "b", "c"}
    assert phases_by_name["a"]._is_resume_frontier is True
    assert phases_by_name["b"]._is_resume_frontier is False
    assert phases_by_name["c"]._is_resume_frontier is False


async def test_no_resume_ignores_checkpoints(linear_flow, make_orchestrator):
    """Without resume, every phase is registered and none is a frontier, despite checkpoints."""
    _write_checkpoints(linear_flow, {"a": {"status": "success"}, "b": {"status": "success"}})
    orchestrator, _, _ = make_orchestrator(linear_flow, resume=False)
    await orchestrator.on_initialize()

    phases_by_name = {p.name: p for p in orchestrator._subscribers.get(PhaseTrigger, [])}
    assert set(phases_by_name) == {"a", "b", "c"}
    assert all(p._is_resume_frontier is False for p in phases_by_name.values())
    ids = _drain_trigger_phase_ids(orchestrator)
    assert ids == [None]  # only the initial trigger, no resume triggers


async def test_resume_keeps_run_artifacts_and_gets_its_own_execution_directory(linear_flow, make_orchestrator):
    """A resume must see the tool files kept for the run, but write per-execution files apart from earlier ones."""
    launch, _, _ = make_orchestrator(linear_flow)
    await launch.on_initialize()
    _write_checkpoints(linear_flow, {"a": {"status": "success"}})
    resume, _, _ = make_orchestrator(linear_flow, resume=True)
    await resume.on_initialize()

    launched, resumed = launch._resources.artifacts, resume._resources.artifacts
    assert launched.run == resumed.run
    assert launched.execution != resumed.execution
    assert launched.execution.parent == resumed.execution.parent


# ---------------------------------------------------------------------------
# Run directory
# ---------------------------------------------------------------------------


async def test_fresh_launch_clears_only_its_own_run_directory(linear_flow, make_orchestrator):
    """A fresh launch must not inherit the previous run's checkpoints or memory, nor touch other runs."""
    run_paths = RunPaths(linear_flow / "runs" / "demo")
    CheckpointManager(run_paths).write_phase_checkpoint("a", make_checkpoint(CheckpointStatus.SUCCESS))
    run_paths.memory_file("a").write_text("previous run")
    sibling = linear_flow / "runs" / "other" / "keep.txt"
    sibling.parent.mkdir()
    sibling.write_text("keep")
    orchestrator, _, _ = make_orchestrator(linear_flow, run_paths=run_paths)

    await orchestrator.on_initialize()

    assert CheckpointManager(run_paths).read() == {}
    assert not run_paths.memory_file("a").exists()
    assert sibling.read_text() == "keep"


async def test_resume_keeps_the_run_directory(linear_flow, make_orchestrator):
    """A resume continues from the files the earlier launch left, so none of them may be removed."""
    _write_checkpoints(linear_flow, {"a": {"status": "success"}})
    memory = RunPaths(linear_flow / "run").memory_file("a")
    memory.write_text("kept")
    orchestrator, _, _ = make_orchestrator(linear_flow, resume=True)

    await orchestrator.on_initialize()

    assert memory.read_text() == "kept"
    assert set(CheckpointManager(RunPaths(linear_flow / "run")).read()) == {"a"}


async def test_fresh_launch_replaces_a_symlinked_run_directory_without_following_it(
    linear_flow, make_orchestrator, tmp_path_factory
):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "keep.txt").write_text("keep")
    run_paths = RunPaths(linear_flow / "run")
    run_paths.root.symlink_to(outside, target_is_directory=True)
    orchestrator, _, _ = make_orchestrator(linear_flow, run_paths=run_paths)

    await orchestrator.on_initialize()

    assert (outside / "keep.txt").read_text() == "keep"
    assert run_paths.root.is_dir() and not run_paths.root.is_symlink()


@pytest.mark.parametrize("resume", [False, True], ids=["fresh", "resume"])
@pytest.mark.parametrize(
    "redirect_before_setup, reason",
    [(True, "outside repository"), (False, "location changed")],
    ids=["before-setup", "after-setup"],
)
async def test_launch_refuses_a_redirected_run_parent(
    linear_flow, make_orchestrator, tmp_path_factory, resume: bool, redirect_before_setup: bool, reason: str
):
    """A redirected parent must not authorize cleanup or writes outside the repository."""
    outside = tmp_path_factory.mktemp("outside")
    keep = outside / "demo" / "keep.txt"
    keep.parent.mkdir()
    keep.write_text("keep")
    runs = linear_flow / "runs"
    if redirect_before_setup:
        runs.symlink_to(outside, target_is_directory=True)
    else:
        runs.mkdir()
    orchestrator, _, _ = make_orchestrator(linear_flow, run_paths=RunPaths(runs / "demo"), resume=resume)
    if not redirect_before_setup:
        runs.rmdir()
        runs.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match=reason):
        await orchestrator.on_initialize()

    assert list(keep.parent.iterdir()) == [keep]
    assert keep.read_text() == "keep"


async def test_resume_corrupt_checkpoints_raises_flow_config_error(linear_flow, make_orchestrator):
    run_paths = RunPaths(linear_flow / "run")
    run_paths.root.mkdir()
    run_paths.checkpoints_file.write_text("{ not: valid: yaml", encoding="utf-8")
    orchestrator, _, _ = make_orchestrator(linear_flow, resume=True)
    with pytest.raises(ConfigError, match="Cannot resume"):
        await orchestrator.on_initialize()


async def test_resume_closure_independent_of_flow_declaration_order(tmp_path, make_orchestrator):
    """A flow declared dependents-first still resolves the resume closure correctly."""
    write(tmp_path / "agents" / "writer.md", "---\ntype: agent\nname: writer\nmodel: sonnet\n---\nsystem prompt")
    write(
        tmp_path / "f.yaml",
        "- type: phase\n  config:\n    name: a\n    agent: writer\n"
        "    tasks:\n      - name: ta\n        prompt: a\n"
        "- type: phase\n  config:\n    name: b\n    agent: writer\n"
        "    tasks:\n      - name: tb\n        prompt: b\n"
        "- type: phase\n  config:\n    name: c\n    agent: writer\n"
        "    tasks:\n      - name: tc\n        prompt: c\n"
        "- type: flow\n  config:\n    name: demo\n"
        "    flow:\n      - phase: c\n        dependencies: [b]\n"
        "      - phase: b\n        dependencies: [a]\n"
        "      - phase: a\n",
    )
    _write_checkpoints(tmp_path, {"a": {"status": "success"}, "b": {"status": "success"}})
    orchestrator, _, _ = make_orchestrator(tmp_path, resume=True)
    await orchestrator.on_initialize()

    processors = orchestrator._subscribers.get(PhaseTrigger, [])
    assert {p.name for p in processors} == {"c"}  # a and b skipped, c is the frontier
    assert processors[0]._is_resume_frontier is True


async def test_outcome_is_succeeded_even_after_recovered_child_error(tmp_path, make_orchestrator):
    """A recovered child AgentErrored notice must not turn a completed run into a failed outcome."""
    from ddev.ai.agent.scope import AgentRole, AgentScope
    from ddev.ai.react.notices import AgentErrored

    class RecoveringPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            scope = AgentScope(owner_id="child", role=AgentRole.SUBAGENT, phase_id=self._phase_id)
            await self._events.notify(AgentErrored(scope, RuntimeError("transient child error")))
            return PhaseOutcome(memory_text="recovered")

    write(
        tmp_path / "f.yaml",
        "- type: phase\n  config:\n    name: a\n    class: RecoveringPhase\n"
        "- type: flow\n  config:\n    name: demo\n    flow:\n      - phase: a\n",
    )
    orchestrator, _, _ = make_orchestrator(
        tmp_path,
        register_phases={"RecoveringPhase": RecoveringPhase},
        grace_period=0.05,
    )

    await orchestrator.run_async()

    assert orchestrator.outcome is not None
    assert orchestrator.outcome.status is RunOutcomeStatus.SUCCEEDED
    assert orchestrator.outcome.failed_phase is None
    assert orchestrator.outcome.error is None


async def test_outcome_is_timed_out_when_run_async_returns_normally(tmp_path, make_orchestrator, provider_registry):
    """A timeout returns normally from run_async() but must record TIMED_OUT after cleanup, not SUCCEEDED."""
    import asyncio

    from ddev.event_bus.orchestrator import OrchestratorTimeout

    class SlowPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            await asyncio.sleep(5)
            return PhaseOutcome(memory_text="never")

    write(
        tmp_path / "f.yaml",
        "- type: phase\n  config:\n    name: a\n    class: SlowPhase\n"
        "- type: flow\n  config:\n    name: demo\n    flow:\n      - phase: a\n",
    )
    orchestrator, _, _ = make_orchestrator(
        tmp_path,
        register_phases={"SlowPhase": SlowPhase},
        runtime_variables={"max_timeout": "0.15"},
        grace_period=0.05,
    )

    await orchestrator.run_async()

    assert orchestrator.outcome is not None
    assert orchestrator.outcome.status is RunOutcomeStatus.TIMED_OUT
    assert isinstance(orchestrator.outcome.error, OrchestratorTimeout)
    assert orchestrator.outcome.failed_phase is None


async def test_outcome_is_cancelled_on_shutdown_and_task_cancellation(tmp_path, make_orchestrator):
    """Both signal-style shutdown cancellation and task cancellation record CANCELLED after cleanup."""
    import asyncio

    from ddev.event_bus.shutdown import ShutdownRequest

    started = asyncio.Event()

    class BlockingPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            started.set()
            await asyncio.sleep(5)
            return PhaseOutcome(memory_text="never")

    write(
        tmp_path / "f.yaml",
        "- type: phase\n  config:\n    name: a\n    class: BlockingPhase\n"
        "- type: flow\n  config:\n    name: demo\n    flow:\n      - phase: a\n",
    )

    # 1. Shutdown request returning normally
    orchestrator, _, _ = make_orchestrator(
        tmp_path,
        register_phases={"BlockingPhase": BlockingPhase},
        grace_period=0.05,
    )
    task = asyncio.create_task(orchestrator.run_async())
    await started.wait()
    orchestrator.request_shutdown(ShutdownRequest.cancelled())
    await task
    assert orchestrator.outcome is not None
    assert orchestrator.outcome.status is RunOutcomeStatus.CANCELLED

    # 2. Task cancellation propagating CancelledError
    started.clear()
    orchestrator2, _, _ = make_orchestrator(
        tmp_path,
        register_phases={"BlockingPhase": BlockingPhase},
        grace_period=0.05,
    )
    task2 = asyncio.create_task(orchestrator2.run_async())
    await started.wait()
    task2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task2
    assert orchestrator2.outcome is not None
    assert orchestrator2.outcome.status is RunOutcomeStatus.CANCELLED


async def test_outcome_is_failed_when_phase_or_cleanup_fails(tmp_path, make_orchestrator):
    """Neither a terminal phase failure nor a resource cleanup failure can report SUCCEEDED."""

    class FailingPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            raise RuntimeError("phase boom")

    class OkPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            return PhaseOutcome(memory_text="ok")

    write(
        tmp_path / "fail.yaml",
        "- type: phase\n  config:\n    name: a\n    class: FailingPhase\n"
        "- type: flow\n  config:\n    name: demo\n    flow:\n      - phase: a\n",
    )
    orchestrator, _, _ = make_orchestrator(
        tmp_path,
        register_phases={"FailingPhase": FailingPhase},
        grace_period=0.05,
    )
    with pytest.raises(RuntimeError, match="phase boom"):
        await orchestrator.run_async()
    assert orchestrator.outcome is not None
    assert orchestrator.outcome.status is RunOutcomeStatus.FAILED
    assert orchestrator.outcome.failed_phase == "a"
    assert isinstance(orchestrator.outcome.error, RuntimeError)

    # Cleanup failure on an otherwise successful run
    write(
        tmp_path / "ok.yaml",
        "- type: phase\n  config:\n    name: ok_phase\n    class: OkPhase\n"
        "- type: flow\n  config:\n    name: ok_flow\n    flow:\n      - phase: ok_phase\n",
    )
    orchestrator2, _, _ = make_orchestrator(
        tmp_path,
        flow_name="ok_flow",
        register_phases={"OkPhase": OkPhase},
        grace_period=0.05,
    )

    async def broken_close() -> None:
        raise RuntimeError("cleanup boom")

    original_init = orchestrator2.on_initialize

    async def init_with_broken_close() -> None:
        await original_init()
        assert orchestrator2._resources is not None
        orchestrator2._resources.close = broken_close  # type: ignore[method-assign]

    orchestrator2.on_initialize = init_with_broken_close  # type: ignore[method-assign]

    with pytest.raises(FatalProcessingError):
        await orchestrator2.run_async()
    assert orchestrator2.outcome is not None
    assert orchestrator2.outcome.status is RunOutcomeStatus.FAILED
    assert isinstance(orchestrator2.outcome.error, RuntimeError)
    assert "cleanup boom" in str(orchestrator2.outcome.error)


async def test_outcome_is_failed_when_phase_raises_cancelled_error_without_run_shutdown(tmp_path, make_orchestrator):
    """A phase raising CancelledError without a run-wide shutdown must not report SUCCEEDED."""
    import asyncio

    dependent_ran = False

    class SelfCancellingPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            raise asyncio.CancelledError("phase cancelled internally")

    class DependentPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            nonlocal dependent_ran
            dependent_ran = True
            return PhaseOutcome(memory_text="should not run")

    write(
        tmp_path / "f.yaml",
        "- type: phase\n  config:\n    name: a\n    class: SelfCancellingPhase\n"
        "- type: phase\n  config:\n    name: b\n    class: DependentPhase\n"
        "- type: flow\n  config:\n    name: demo\n"
        "    flow:\n      - phase: a\n      - phase: b\n        dependencies: [a]\n",
    )
    orchestrator, _, _ = make_orchestrator(
        tmp_path,
        register_phases={"SelfCancellingPhase": SelfCancellingPhase, "DependentPhase": DependentPhase},
        grace_period=0.05,
    )

    await orchestrator.run_async()

    assert dependent_ran is False
    assert CheckpointManager(RunPaths(tmp_path / "run")).read() == {}
    assert orchestrator.outcome is not None
    assert orchestrator.outcome.status is RunOutcomeStatus.FAILED
    assert orchestrator.outcome.error is not None
    assert "a, b" in str(orchestrator.outcome.error)


@pytest.mark.parametrize(
    "cancel_when",
    ["during-drain", "after-on-finalize"],
    ids=["repeated-cancel-during-drain", "cancel-as-finalize-completes"],
)
async def test_cancellation_during_finalize_finishes_cleanup_and_records_outcome(
    tmp_path, make_orchestrator, cancel_when
):
    """Cancelling while draining or as finalize completes runs cleanup once, records CANCELLED, and propagates."""
    import asyncio

    class OkPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            return PhaseOutcome(memory_text="ok")

    write(
        tmp_path / "f.yaml",
        "- type: phase\n  config:\n    name: a\n    class: OkPhase\n"
        "- type: flow\n  config:\n    name: demo\n    flow:\n      - phase: a\n",
    )
    orchestrator, _, _ = make_orchestrator(
        tmp_path,
        register_phases={"OkPhase": OkPhase},
        grace_period=0.05,
    )

    drain_entered = asyncio.Event()
    release_drain = asyncio.Event()
    close_calls = 0

    original_drain = orchestrator._drain_executor
    original_init = orchestrator.on_initialize
    original_on_finalize = orchestrator.on_finalize

    async def init_with_tracked_close() -> None:
        await original_init()
        assert orchestrator._resources is not None
        original_close = orchestrator._resources.close

        async def tracked_close() -> None:
            nonlocal close_calls
            close_calls += 1
            await original_close()

        orchestrator._resources.close = tracked_close  # type: ignore[method-assign]

    orchestrator.on_initialize = init_with_tracked_close  # type: ignore[method-assign]

    if cancel_when == "during-drain":

        async def blocking_drain() -> None:
            drain_entered.set()
            await release_drain.wait()
            await original_drain()

        orchestrator._drain_executor = blocking_drain  # type: ignore[method-assign]

    task: asyncio.Task[None] | None = None

    if cancel_when == "after-on-finalize":

        async def cancelling_on_finalize(exception: Exception | None) -> None:
            await original_on_finalize(exception)
            assert orchestrator.outcome is not None
            assert orchestrator.outcome.status is RunOutcomeStatus.SUCCEEDED
            assert task is not None
            # Cancel the outer task after on_finalize finishes, with no further await,
            # so finalize_task completes before the outer shield handles CancelledError.
            assert task.cancel("cancel after on_finalize") is True

        orchestrator.on_finalize = cancelling_on_finalize  # type: ignore[method-assign]

    async with asyncio.timeout(5):
        task = asyncio.create_task(orchestrator.run_async())
        if cancel_when == "during-drain":
            await drain_entered.wait()
            # Repeated caller cancellations while draining must not return early or close resources early.
            assert task.cancel("first cancel") is True
            await asyncio.sleep(0)
            assert task.cancel("second cancel") is True
            await asyncio.sleep(0)
            assert not task.done()
            assert close_calls == 0
            assert orchestrator.outcome is None
            release_drain.set()

        with pytest.raises(asyncio.CancelledError):
            await task

    assert close_calls == 1
    assert orchestrator.outcome is not None
    assert orchestrator.outcome.status is RunOutcomeStatus.CANCELLED
