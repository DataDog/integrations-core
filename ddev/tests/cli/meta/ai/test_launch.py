# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Tests for Textual-free flow launch preparation and execution."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from ddev.ai.agent.anthropic_provider import DEFAULT_MODEL
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.engine import ResumeConfiguration
from ddev.ai.config.models import FlowEntry, PhaseConfig, ResolvedFlow
from ddev.ai.model_catalog import Route
from ddev.ai.phases.base import Phase, PhaseOutcome
from ddev.ai.phases.notices import PhaseStarted
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.runtime.checkpoints import CheckpointManager, CheckpointStatus
from ddev.ai.runtime.connections import RunRoute
from ddev.ai.runtime.errors import CredentialRefreshError, RefreshFailureCause
from ddev.ai.runtime.model_selection import RunModelSelection
from ddev.ai.runtime.orchestrator import RunOutcomeStatus
from ddev.ai.runtime.tokens import DirectTokenProducer
from ddev.cli.meta.ai import launch as launch_module
from ddev.cli.meta.ai.launch import (
    PreparedFlowLaunch,
    build_orchestrator,
    prepare_flow_launch,
    run_flow,
    run_orchestrator,
)
from ddev.cli.meta.ai.runs import ai_runs_dir, flow_slug
from ddev.event_bus.orchestrator import OrchestratorTimeout


class OkPhase(Phase):
    async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
        return PhaseOutcome(memory_text="ok")


class SlowPhase(Phase):
    async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
        await asyncio.sleep(5)
        return PhaseOutcome(memory_text="never")


def _provider_registry() -> tuple[AgentProviderRegistry, MagicMock]:
    registry = AgentProviderRegistry(make_direct_tokens=lambda: DirectTokenProducer({"anthropic": lambda: "test"}))
    provider = MagicMock()
    provider.default_model.return_value = DEFAULT_MODEL
    provider.supported_models.return_value = frozenset({DEFAULT_MODEL})
    provider.for_run.return_value = provider
    provider.close = AsyncMock()
    registry.register("anthropic", provider)
    return registry, provider


def _deterministic_flow(
    name: str = "Deterministic Flow",
    phases: list[tuple[str, str, list[str]]] | None = None,
) -> ResolvedFlow:
    phase_defs = phases or [("step_one", "DeterministicPhase", [])]
    return ResolvedFlow(
        name=name,
        description="Deterministic flow for launch tests",
        agents={},
        phases={phase_id: PhaseConfig(name=phase_id, **{"class": cls_name}) for phase_id, cls_name, _ in phase_defs},
        flow=[FlowEntry(phase=phase_id, dependencies=deps) for phase_id, _, deps in phase_defs],
        variables={},
    )


def make_prepared_launch(
    repo_root: str | Path,
    phase_classes: dict[str, type[Phase]],
    *,
    name: str = "Deterministic Flow",
    phases: list[tuple[str, str, list[str]]] | None = None,
    runtime_variables: dict[str, Any] | None = None,
    resume: bool = False,
    resume_config: ResumeConfiguration | None = None,
    provider_registry: AgentProviderRegistry | None = None,
) -> PreparedFlowLaunch:
    """Build a prepared deterministic launch for tests without duplicating registry/flow setup."""
    phase_registry = PhaseRegistry()
    for cls_name, phase_cls in phase_classes.items():
        phase_registry.register(cls_name, phase_cls)
    if phases is None:
        if len(phase_classes) != 1:
            raise ValueError("Pass explicit phases when registering multiple phase classes.")
        only_cls_name = next(iter(phase_classes))
        phases = [("step_one", only_cls_name, [])]
    flow = _deterministic_flow(name=name, phases=phases)
    registry = provider_registry if provider_registry is not None else _provider_registry()[0]
    variables = {"integration": "acme", **(runtime_variables or {})}
    return prepare_flow_launch(
        flow,
        repo_root=repo_root,
        phase_registry=phase_registry,
        provider_registry=registry,
        runtime_variables=variables,
        resume=resume,
        resume_config=resume_config,
    )


def test_deterministic_flow_runs_through_launch_path_without_importing_textual(tmp_path: Path):
    """Running a deterministic flow through prepare_flow_launch + run_flow must never import Textual."""
    script = """
import asyncio
import json
import sys
from pathlib import Path

from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import FlowEntry, PhaseConfig, ResolvedFlow
from ddev.ai.phases.base import Phase, PhaseOutcome
from ddev.ai.phases.notices import PhaseFinished, PhaseStarted
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.run_events import Notice
from ddev.ai.runtime.notices import RouteSelected
from ddev.cli.meta.ai.launch import prepare_flow_launch, run_flow


class RecordingPhase(Phase):
    async def execute(self, context):
        target = Path(context["out_file"])
        target.write_text(f"ran:{context['integration']}", encoding="utf-8")
        return PhaseOutcome(memory_text="done")


async def main() -> None:
    repo_root = Path(sys.argv[1])
    out_file = repo_root / "result.txt"
    phase_registry = PhaseRegistry()
    phase_registry.register("RecordingPhase", RecordingPhase)
    flow = ResolvedFlow(
        name="Headless Deterministic",
        description="No TUI",
        agents={},
        phases={"step": PhaseConfig(name="step", **{"class": "RecordingPhase"})},
        flow=[FlowEntry(phase="step")],
        variables={},
    )
    prepared = prepare_flow_launch(
        flow,
        repo_root=repo_root,
        phase_registry=phase_registry,
        provider_registry=AgentProviderRegistry(),
        runtime_variables={"integration": "acme", "out_file": str(out_file)},
    )
    observed = []

    async def record(notice: Notice) -> None:
        observed.append(type(notice).__name__)

    outcome = await run_flow(
        prepared,
        observe=lambda events: events.subscribe(Notice, record, exact=False),
        grace_period=0.05,
    )
    textual_modules = [name for name in sys.modules if name == "textual" or name.startswith("textual.")]
    tui_modules = [name for name in sys.modules if name.startswith("ddev.cli.meta.ai.tui")]
    print(
        json.dumps(
            {
                "status": outcome.status.value,
                "output": out_file.read_text(encoding="utf-8"),
                "checkpoint_exists": prepared.run_paths.checkpoints_file.is_file(),
                "observed": observed,
                "textual_modules": textual_modules,
                "tui_modules": tui_modules,
            }
        )
    )


asyncio.run(main())
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(completed.stdout)
    assert payload["status"] == "succeeded"
    assert payload["output"] == "ran:acme"
    assert payload["checkpoint_exists"] is True
    assert "RouteSelected" in payload["observed"]
    assert payload["observed"].index("RouteSelected") < payload["observed"].index("PhaseStarted")
    assert "PhaseFinished" in payload["observed"]
    assert payload["textual_modules"] == []
    assert payload["tui_modules"] == []


def test_prepare_flow_launch_preserves_paths_policy_and_saved_configuration(tmp_path: Path):
    """Shared preparation preserves write_root, FileAccessPolicy, RunPaths, and resume configuration."""
    flow = _deterministic_flow()
    provider_registry, _ = _provider_registry()
    phase_registry = PhaseRegistry()
    saved = RunModelSelection(route=RunRoute(Route.DIRECT, Route.DIRECT), agents={})
    resume_config = ResumeConfiguration(flow=flow, registry=provider_registry, selection=saved)

    # Fresh launch ignores any stray resume_config and resolves paths under the checkout.
    fresh = prepare_flow_launch(
        flow,
        repo_root=tmp_path,
        phase_registry=phase_registry,
        provider_registry=provider_registry,
        runtime_variables={"integration": "Acme Exporter"},
        resume=False,
        resume_config=resume_config,
    )
    assert fresh.write_root == tmp_path
    assert fresh.run_paths.root == ai_runs_dir(tmp_path) / flow_slug(flow)
    assert fresh.file_access_policy.write_root == tmp_path
    assert fresh.resume is None

    # Resume resolves saved configuration via resolve_resume when resume_config is not provided.
    resolved_calls: list[tuple[str, Path]] = []

    def resolve_resume(name: str, runs_dir: Path) -> ResumeConfiguration:
        resolved_calls.append((name, runs_dir))
        return resume_config

    resumed = prepare_flow_launch(
        flow,
        repo_root=tmp_path,
        phase_registry=phase_registry,
        provider_registry=provider_registry,
        runtime_variables={"integration": "Acme Exporter"},
        resume=True,
        resolve_resume=resolve_resume,
    )
    assert resumed.resume is resume_config
    assert resolved_calls == [(flow.name, ai_runs_dir(tmp_path))]


@pytest.mark.parametrize(
    ("setup_kind", "kwargs", "match"),
    [
        pytest.param(
            "run_root_outside",
            {"runtime_variables": {"integration": "acme"}, "resume": False},
            "outside repository",
            id="run-root-symlink-outside-repo",
        ),
        pytest.param(
            "run_dir_outside",
            {"runtime_variables": {"integration": "acme"}, "resume": True},
            "redirected flow directory",
            id="resume-dir-symlink-outside-run-root",
        ),
        pytest.param(
            "none",
            {"runtime_variables": {}, "resume": False},
            "required 'integration' input",
            id="missing-integration",
        ),
        pytest.param(
            "none",
            {"runtime_variables": {"integration": "acme"}, "resume": True},
            "resume_config or resolve_resume",
            id="resume-without-resolver",
        ),
    ],
)
def test_prepare_flow_launch_rejects_invalid_target_or_inputs(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, setup_kind: str, kwargs: dict[str, Any], match: str
):
    """Preparation rejects unsafe symlinked run locations and missing required launch inputs before execution."""
    flow = _deterministic_flow()
    outside = tmp_path_factory.mktemp("outside")
    if setup_kind == "run_root_outside":
        (tmp_path / ".ddev").mkdir()
        (tmp_path / ".ddev" / "togo-executions").symlink_to(outside, target_is_directory=True)
    elif setup_kind == "run_dir_outside":
        run_root = ai_runs_dir(tmp_path)
        run_root.mkdir(parents=True)
        (run_root / flow_slug(flow)).symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match=match):
        prepare_flow_launch(
            flow,
            repo_root=tmp_path,
            phase_registry=PhaseRegistry(),
            provider_registry=AgentProviderRegistry(),
            **kwargs,
        )


@pytest.mark.parametrize(
    "rel_path",
    [
        pytest.param("missing", id="missing-dir"),
        pytest.param("regular_file", id="regular-file"),
        pytest.param(
            "missing/../checkout",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX path traversal semantics"),
            id="missing-parent-traversal",
        ),
        pytest.param(
            "regular_file/../checkout",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX path traversal semantics"),
            id="file-parent-traversal",
        ),
    ],
)
def test_prepare_flow_launch_rejects_invalid_checkout_root(tmp_path: Path, rel_path: str):
    """Preparation must reject nonexistent, non-directory, or invalidly traversed checkout roots."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (tmp_path / "regular_file").write_text("not a dir", encoding="utf-8")

    with pytest.raises(ValueError, match="does not exist or is not a directory"):
        make_prepared_launch(tmp_path / rel_path, {"DeterministicPhase": OkPhase})


@pytest.mark.parametrize("path_kind", ["existing-parent-traversal", "symlink"])
def test_prepare_flow_launch_accepts_valid_checkout_paths(tmp_path: Path, path_kind: str):
    """Valid existing-parent traversal and symlinked checkout roots resolve to the real checkout."""
    checkout = tmp_path / "checkout"
    sibling = tmp_path / "sibling"
    checkout.mkdir()
    sibling.mkdir()

    if path_kind == "existing-parent-traversal":
        repo_root = sibling / ".." / "checkout"
    else:
        link = tmp_path / "checkout-link"
        try:
            link.symlink_to(checkout, target_is_directory=True)
        except OSError:
            pytest.skip("Symlink creation is unavailable on this platform")
        repo_root = link

    prepared = make_prepared_launch(repo_root, {"DeterministicPhase": OkPhase})
    assert prepared.write_root == checkout.resolve()
    assert prepared.run_parent == ai_runs_dir(checkout.resolve())
    assert not prepared.run_paths.root.exists()


@pytest.mark.parametrize("failure_mode", ["failed", "cancelled"], ids=["failed-preflight", "cancelled-preflight"])
async def test_failed_or_cancelled_preflight_preserves_prior_state(tmp_path: Path, failure_mode: str, monkeypatch):
    """Failed or cancelled preflight must preserve prior run state and close run resources."""
    from ddev.ai.runtime.resources import RunResources

    class UnusedPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            raise AssertionError("Phase must not run when preflight does not succeed")

    prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": UnusedPhase})
    prepared.run_paths.root.mkdir(parents=True)
    prior_file = prepared.run_paths.root / "keep.txt"
    prior_file.write_text("previous run", encoding="utf-8")

    preflight_error = CredentialRefreshError(
        Route.AI_GATEWAY,
        RefreshFailureCause.LOGIN_FAILED,
        "Gateway login failed.",
        ("Run dd-auth login.",),
        startup=True,
    )

    async def failing_prepare(self, *args: Any, **kwargs: Any) -> Any:
        if failure_mode == "cancelled":
            raise asyncio.CancelledError("user cancelled login")
        raise preflight_error

    monkeypatch.setattr(RunResources, "prepare", failing_prepare)

    if failure_mode == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await run_flow(prepared, grace_period=0.05)
    else:
        outcome = await run_flow(prepared, grace_period=0.05)
        assert outcome.status is RunOutcomeStatus.FAILED
        assert outcome.error is preflight_error
        assert outcome.failed_phase is None

    assert prior_file.read_text(encoding="utf-8") == "previous run"


async def test_fresh_launch_initializes_once_and_resume_retains_completed_work(tmp_path: Path, monkeypatch):
    """Resume skips completed phases and keeps their artifacts; a fresh launch resets and initializes once."""
    from ddev.ai.runtime.orchestrator import PhaseOrchestrator

    executions: list[str] = []
    fail_second = True

    class FirstPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            executions.append("first")
            return PhaseOutcome(memory_text="first-memory")

    class SecondPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            executions.append("second")
            if fail_second:
                raise RuntimeError("second failed on first try")
            return PhaseOutcome(memory_text="second-memory")

    phase_classes = {"FirstPhase": FirstPhase, "SecondPhase": SecondPhase}
    phases = [("first", "FirstPhase", []), ("second", "SecondPhase", ["first"])]
    provider_registry, _ = _provider_registry()

    # 1. First fresh launch: phase 1 completes, phase 2 fails.
    first_launch = make_prepared_launch(
        tmp_path, phase_classes, name="Two Step", phases=phases, provider_registry=provider_registry
    )
    outcome1 = await run_flow(first_launch, grace_period=0.05)
    assert outcome1.status is RunOutcomeStatus.FAILED
    assert outcome1.failed_phase == "second"
    assert executions == ["first", "second"]
    marker = first_launch.run_paths.root / "completed-marker.txt"
    marker.write_text("from-first-run", encoding="utf-8")

    # 2. Resume: phase 1 is retained (not re-executed), phase 2 succeeds, marker is kept.
    fail_second = False
    saved = RunModelSelection(route=RunRoute(Route.DIRECT, Route.DIRECT), agents={})
    resume_launch = make_prepared_launch(
        tmp_path,
        phase_classes,
        name="Two Step",
        phases=phases,
        provider_registry=provider_registry,
        resume=True,
        resume_config=ResumeConfiguration(flow=first_launch.flow, registry=provider_registry, selection=saved),
    )
    outcome2 = await run_flow(resume_launch, grace_period=0.05)
    assert outcome2.status is RunOutcomeStatus.SUCCEEDED
    assert executions == ["first", "second", "second"]
    assert marker.read_text(encoding="utf-8") == "from-first-run"
    checkpoints = CheckpointManager(resume_launch.run_paths).read()
    assert checkpoints["first"].status is CheckpointStatus.SUCCESS
    assert checkpoints["second"].status is CheckpointStatus.SUCCESS

    # 3. Fresh launch: clears previous marker, initializes once, and runs both phases again.
    open_calls = 0
    original_open = PhaseOrchestrator._open_run_directory

    def tracked_open(self: PhaseOrchestrator) -> None:
        nonlocal open_calls
        open_calls += 1
        original_open(self)

    monkeypatch.setattr(PhaseOrchestrator, "_open_run_directory", tracked_open)

    fresh_launch = make_prepared_launch(
        tmp_path, phase_classes, name="Two Step", phases=phases, provider_registry=provider_registry
    )
    outcome3 = await run_flow(fresh_launch, grace_period=0.05)
    assert outcome3.status is RunOutcomeStatus.SUCCEEDED
    assert executions == ["first", "second", "second", "first", "second"]
    assert not marker.exists()
    assert open_calls == 1
    assert fresh_launch.run_paths.model_selection_file.is_file()
    assert fresh_launch.run_paths.checkpoints_file.is_file()


async def test_run_flow_drains_background_notice_tasks_before_returning(tmp_path: Path):
    """Background notice tasks scheduled on the run's task group must finish before run_flow returns."""
    notice_finished = False
    notice_task: asyncio.Task[Any] | None = None

    class BackgroundNoticePhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            await self._events.notify(PhaseStarted(self._phase_id), block=False)
            return PhaseOutcome(memory_text="done")

    prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": BackgroundNoticePhase})

    async def slow_subscriber(_notice: PhaseStarted) -> None:
        nonlocal notice_finished, notice_task
        notice_task = asyncio.current_task()
        await asyncio.sleep(0.05)
        notice_finished = True

    outcome = await run_flow(
        prepared,
        observe=lambda events: events.subscribe(PhaseStarted, slow_subscriber),
        grace_period=0.05,
    )

    assert outcome.status is RunOutcomeStatus.SUCCEEDED
    assert notice_finished is True
    assert notice_task is not None and notice_task.done()


async def test_run_flow_reports_timeout_and_cancels_in_flight_notice_tasks(tmp_path: Path):
    """A timed-out run returns TIMED_OUT (not SUCCEEDED), and task cancellation drains notice tasks."""
    from ddev.ai.run_events import Notice

    class BackgroundNotice(Notice):
        pass

    phase_started = asyncio.Event()
    notice_started = asyncio.Event()
    notice_cancelled = asyncio.Event()

    class BlockingNoticePhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            await self._events.notify(BackgroundNotice(), block=False)
            phase_started.set()
            await asyncio.sleep(5)
            return PhaseOutcome(memory_text="never")

    # 1. Timeout returns TIMED_OUT without raising.
    timed_out_launch = make_prepared_launch(
        tmp_path, {"DeterministicPhase": BlockingNoticePhase}, runtime_variables={"max_timeout": "0.15"}
    )
    timeout_outcome = await run_flow(timed_out_launch, grace_period=0.05)
    assert timeout_outcome.status is RunOutcomeStatus.TIMED_OUT
    assert isinstance(timeout_outcome.error, OrchestratorTimeout)

    # 2. Cancelling the run task cancels and awaits in-flight background notice tasks before propagating.
    phase_started.clear()
    cancel_launch = make_prepared_launch(tmp_path, {"DeterministicPhase": BlockingNoticePhase})

    async def hanging_subscriber(_notice: BackgroundNotice) -> None:
        notice_started.set()
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            notice_cancelled.set()
            raise

    async with asyncio.timeout(5):
        task = asyncio.create_task(
            run_flow(
                cancel_launch,
                observe=lambda events: events.subscribe(BackgroundNotice, hanging_subscriber),
                grace_period=0.05,
            )
        )
        await phase_started.wait()
        await notice_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert notice_cancelled.is_set()


async def test_run_flow_does_not_report_success_when_phase_cancels_without_shutdown(tmp_path: Path):
    """run_flow propagates the harness FAILED outcome when a phase cancels without a run-wide shutdown."""

    class SelfCancellingPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            raise asyncio.CancelledError("cancelled inside phase")

    prepared = make_prepared_launch(tmp_path, {"SelfCancellingPhase": SelfCancellingPhase}, name="Incomplete Flow")

    outcome = await run_flow(prepared, grace_period=0.05)

    assert outcome.status is RunOutcomeStatus.FAILED
    assert outcome.error is not None
    assert "step_one" in str(outcome.error)


async def test_prepared_launch_stays_bound_to_original_checkout_after_chdir(tmp_path: Path, monkeypatch):
    """Changing cwd after preparing a relative-path launch must still execute in the original checkout."""
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    checkout_a.mkdir()
    checkout_b.mkdir()

    phase_registry = PhaseRegistry()
    phase_registry.register("DeterministicPhase", OkPhase)
    flow = _deterministic_flow()
    provider_registry, _ = _provider_registry()

    monkeypatch.chdir(checkout_a)
    prepared = prepare_flow_launch(
        flow,
        repo_root=Path("."),
        phase_registry=phase_registry,
        provider_registry=provider_registry,
        runtime_variables={"integration": "acme"},
    )
    monkeypatch.chdir(checkout_b)

    outcome = await run_flow(prepared, grace_period=0.05)

    assert outcome.status is RunOutcomeStatus.SUCCEEDED
    assert prepared.write_root == checkout_a.resolve()
    assert prepared.run_paths.checkpoints_file.is_file()
    assert prepared.run_paths.root.is_relative_to(checkout_a.resolve())
    assert not ai_runs_dir(checkout_b).exists()


@pytest.mark.parametrize("target_kind", ["in-repo", "outside-repo"], ids=["in-repo-redirect", "outside-repo-redirect"])
async def test_prepared_launch_refuses_parent_redirect_before_build(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, target_kind: str
):
    """Swapping the run-root symlink between preparation and orchestrator build must not alter saved state."""
    prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": OkPhase})

    redirect_target = (
        tmp_path / "other-dir" if target_kind == "in-repo" else tmp_path_factory.mktemp("outside-redirect")
    )
    saved_run_dir = redirect_target / flow_slug(prepared.flow)
    saved_run_dir.mkdir(parents=True)
    keep = saved_run_dir / "keep.txt"
    keep.write_text("preserve me", encoding="utf-8")

    run_root = ai_runs_dir(tmp_path)
    run_root.parent.mkdir(parents=True, exist_ok=True)
    run_root.symlink_to(redirect_target, target_is_directory=True)

    outcome = await run_flow(prepared, grace_period=0.05)

    assert outcome.status is RunOutcomeStatus.FAILED
    assert outcome.error is not None
    assert "location changed" in str(outcome.error)
    assert keep.read_text(encoding="utf-8") == "preserve me"


async def test_run_flow_cancellation_interrupts_stalled_timeout_observer(tmp_path: Path, monkeypatch):
    """Cancelling run_flow() while a RunTimedOut observer stalls must interrupt it after cleanup and TIMED_OUT."""
    from ddev.ai.runtime.notices import RunTimedOut
    from ddev.ai.runtime.orchestrator import PhaseOrchestrator
    from ddev.ai.runtime.resources import RunResources

    prepared = make_prepared_launch(
        tmp_path, {"DeterministicPhase": SlowPhase}, runtime_variables={"max_timeout": "0.15"}
    )

    created: list[PhaseOrchestrator] = []
    close_calls = 0
    observer_entered = asyncio.Event()
    release_observer = asyncio.Event()
    observer_cancelled = asyncio.Event()

    original_build = launch_module.build_orchestrator
    original_close = RunResources.close

    def capturing_build(*args: Any, **kwargs: Any) -> PhaseOrchestrator:
        orchestrator = original_build(*args, **kwargs)
        created.append(orchestrator)
        return orchestrator

    async def tracked_close(self: RunResources) -> None:
        nonlocal close_calls
        close_calls += 1
        await original_close(self)

    monkeypatch.setattr(launch_module, "build_orchestrator", capturing_build)
    monkeypatch.setattr(RunResources, "close", tracked_close)

    async def stalled_timeout_observer(_notice: RunTimedOut) -> None:
        observer_entered.set()
        try:
            await release_observer.wait()
        except asyncio.CancelledError:
            observer_cancelled.set()
            raise

    task = asyncio.create_task(
        run_flow(
            prepared,
            observe=lambda events: events.subscribe(RunTimedOut, stalled_timeout_observer),
            grace_period=0.05,
        )
    )
    try:
        async with asyncio.timeout(5):
            await observer_entered.wait()
            assert close_calls == 1
            assert len(created) == 1
            assert created[0].outcome is not None
            assert created[0].outcome.status is RunOutcomeStatus.TIMED_OUT

            assert task.cancel("cancel stalled timeout observer") is True
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        release_observer.set()

    assert observer_cancelled.is_set()
    assert close_calls == 1


@pytest.mark.parametrize("redirect_when", ["before-run", "during-preflight"])
@pytest.mark.parametrize("target_kind", ["outside", "sibling"])
async def test_resume_refuses_flow_directory_redirect(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch, redirect_when: str, target_kind: str
):
    """Redirecting a resumed flow directory (outside or to a sibling flow) must be refused without writes."""
    from ddev.ai.runtime.resources import RunResources

    provider_registry, _ = _provider_registry()
    saved = RunModelSelection(route=RunRoute(Route.DIRECT, Route.DIRECT), agents={})
    flow = _deterministic_flow()
    prepared = make_prepared_launch(
        tmp_path,
        {"DeterministicPhase": OkPhase},
        provider_registry=provider_registry,
        resume=True,
        resume_config=ResumeConfiguration(flow=flow, registry=provider_registry, selection=saved),
    )
    prepared.run_paths.root.mkdir(parents=True)
    (prepared.run_paths.root / "orig.txt").write_text("original", encoding="utf-8")
    backup = tmp_path / "orig-backup"

    if target_kind == "outside":
        target = tmp_path_factory.mktemp("outside-resume")
    else:
        target = ai_runs_dir(tmp_path) / "other-flow-1234"
        target.mkdir(parents=True)
        (target / "checkpoints.yaml").write_text("step_one:\n  status: success\n", encoding="utf-8")
    (target / "keep.txt").write_text("untouched", encoding="utf-8")
    expected_target_files = sorted(p.name for p in target.iterdir())

    def redirect_run_dir() -> None:
        prepared.run_paths.root.rename(backup)
        prepared.run_paths.root.symlink_to(target, target_is_directory=True)

    checkpoint_reads = 0
    preflight_calls = 0
    original_read = CheckpointManager.read
    original_prepare = RunResources.prepare

    def tracked_read(self: CheckpointManager) -> Any:
        nonlocal checkpoint_reads
        checkpoint_reads += 1
        return original_read(self)

    async def tracked_prepare(self: RunResources, *args: Any, **kwargs: Any) -> Any:
        nonlocal preflight_calls
        preflight_calls += 1
        result = await original_prepare(self, *args, **kwargs)
        if redirect_when == "during-preflight":
            redirect_run_dir()
        return result

    monkeypatch.setattr(CheckpointManager, "read", tracked_read)
    monkeypatch.setattr(RunResources, "prepare", tracked_prepare)

    if redirect_when == "before-run":
        redirect_run_dir()

    async with asyncio.timeout(5):
        outcome = await run_flow(prepared, grace_period=0.05)

    assert outcome.status is RunOutcomeStatus.FAILED
    assert outcome.error is not None
    assert "redirected flow directory" in str(outcome.error)
    assert checkpoint_reads == (0 if redirect_when == "before-run" else 1)
    assert preflight_calls == (0 if redirect_when == "before-run" else 1)
    assert (backup / "orig.txt").read_text(encoding="utf-8") == "original"
    assert sorted(p.name for p in target.iterdir()) == expected_target_files
    assert (target / "keep.txt").read_text(encoding="utf-8") == "untouched"


@pytest.mark.parametrize("expire_during", ["preflight", "cleanup"])
async def test_run_flow_propagates_timeout_cancellation_when_cleanup_fails(
    tmp_path: Path, monkeypatch, expire_during: str
):
    """When outer asyncio.timeout expires during preflight or cleanup and close fails, TimeoutError propagates."""
    from ddev.ai.runtime.orchestrator import PhaseOrchestrator
    from ddev.ai.runtime.resources import RunResources

    prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": OkPhase})
    created: list[PhaseOrchestrator] = []
    close_calls = 0
    cleanup_error = RuntimeError("cleanup boom")
    deadline_holder: list[asyncio.Timeout] = []

    original_prepare = RunResources.prepare
    original_close = RunResources.close

    async def controlled_prepare(self: RunResources, *args: Any, **kwargs: Any) -> Any:
        if expire_during == "preflight":
            deadline_holder[0].reschedule(asyncio.get_running_loop().time())
            await asyncio.sleep(0)
        return await original_prepare(self, *args, **kwargs)

    async def failing_close(self: RunResources) -> None:
        nonlocal close_calls
        close_calls += 1
        await original_close(self)
        if expire_during == "cleanup":
            deadline_holder[0].reschedule(asyncio.get_running_loop().time())
            await asyncio.sleep(0)
        raise cleanup_error

    monkeypatch.setattr(RunResources, "prepare", controlled_prepare)
    monkeypatch.setattr(RunResources, "close", failing_close)

    def capturing_build(events: Any) -> PhaseOrchestrator:
        orchestrator = build_orchestrator(prepared, events, grace_period=0.05)
        created.append(orchestrator)
        return orchestrator

    async with asyncio.timeout(5):
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(None) as deadline:
                deadline_holder.append(deadline)
                await run_orchestrator(capturing_build)

    assert close_calls == 1
    assert len(created) == 1
    assert created[0].outcome is not None
    assert created[0].outcome.status is RunOutcomeStatus.FAILED
    assert created[0].outcome.error is cleanup_error
