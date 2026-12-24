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
    CHECKOUT_LOCK_FILENAME,
    LaunchIntent,
    LaunchMode,
    LaunchRefusalReason,
    LaunchRefusedError,
    PreparedFlowLaunch,
    RunTargetState,
    build_orchestrator,
    checkout_lock,
    inspect_run_target,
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
    intent: LaunchIntent | None = None,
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
        intent=intent if intent is not None else LaunchIntent.fresh_only(),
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
        intent=LaunchIntent.fresh_only(),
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
        intent=LaunchIntent.resume(),
        resolve_resume=resolve_resume,
    )
    assert resumed.resume is resume_config
    assert resolved_calls == [(flow.name, ai_runs_dir(tmp_path))]


@pytest.mark.parametrize(
    ("setup_kind", "kwargs", "expected_error", "match"),
    [
        pytest.param(
            "missing_repo",
            {"runtime_variables": {"integration": "acme"}},
            LaunchRefusedError,
            "missing or non-directory checkout",
            id="missing-repo-root",
        ),
        pytest.param(
            "ddev_symlink",
            {"runtime_variables": {"integration": "acme"}},
            LaunchRefusedError,
            "symlinked .ddev",
            id="ddev-dir-symlink",
        ),
        pytest.param(
            "run_root_outside",
            {"runtime_variables": {"integration": "acme"}},
            LaunchRefusedError,
            "outside repository",
            id="run-root-symlink-outside-repo",
        ),
        pytest.param(
            "run_dir_outside",
            {"runtime_variables": {"integration": "acme"}, "intent": LaunchIntent.resume()},
            LaunchRefusedError,
            "symlinked run directory",
            id="resume-dir-symlink-outside-run-root",
        ),
        pytest.param(
            "run_dir_outside",
            {"runtime_variables": {"integration": "acme"}},
            LaunchRefusedError,
            "symlinked run directory",
            id="fresh-dir-symlink-outside-run-root",
        ),
        pytest.param(
            "run_dir_file",
            {"runtime_variables": {"integration": "acme"}},
            LaunchRefusedError,
            "non-directory run target",
            id="run-dir-is-regular-file",
        ),
        pytest.param(
            "lock_symlink",
            {"runtime_variables": {"integration": "acme"}},
            LaunchRefusedError,
            "unsafe checkout lock path",
            id="lock-file-symlink",
        ),
        pytest.param(
            "none",
            {"runtime_variables": {}},
            ValueError,
            "required 'integration' input",
            id="missing-integration",
        ),
        pytest.param(
            "none",
            {"runtime_variables": {"integration": "acme"}, "intent": LaunchIntent.resume()},
            ValueError,
            "resume_config or resolve_resume",
            id="resume-without-resolver",
        ),
        pytest.param(
            "none",
            {"runtime_variables": {"integration": "acme"}, "intent": "invalid"},
            ValueError,
            "Invalid launch intent",
            id="invalid-intent-object",
        ),
    ],
)
def test_prepare_flow_launch_rejects_invalid_target_or_inputs(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch,
    setup_kind: str,
    kwargs: dict[str, Any],
    expected_error: type[Exception],
    match: str,
):
    """Preparation rejects unsafe run locations and invalid launch inputs before execution."""
    from ddev.cli.meta.ai import checkout as checkout_module

    flow = _deterministic_flow()
    outside = tmp_path_factory.mktemp("outside")
    repo_root = tmp_path
    if setup_kind == "missing_repo":
        repo_root = tmp_path / "does-not-exist"
    elif setup_kind == "ddev_symlink":
        (tmp_path / ".ddev").symlink_to(outside, target_is_directory=True)
    elif setup_kind == "run_root_outside":
        (tmp_path / ".ddev").mkdir()
        (tmp_path / ".ddev" / "togo-executions").symlink_to(outside, target_is_directory=True)
    elif setup_kind == "run_dir_outside":
        run_root = ai_runs_dir(tmp_path)
        run_root.mkdir(parents=True)
        (run_root / flow_slug(flow)).symlink_to(outside, target_is_directory=True)
    elif setup_kind == "run_dir_file":
        run_root = ai_runs_dir(tmp_path)
        run_root.mkdir(parents=True)
        (run_root / flow_slug(flow)).write_text("not a directory", encoding="utf-8")
    elif setup_kind == "lock_symlink":
        monkeypatch.setattr(checkout_module.sys, "platform", "win32")
        ddev_dir = tmp_path / ".ddev"
        ddev_dir.mkdir(parents=True)
        (ddev_dir / CHECKOUT_LOCK_FILENAME).symlink_to(outside / "lock")

    with pytest.raises(expected_error, match=match) as exc_info:
        prepare_flow_launch(
            flow,
            repo_root=repo_root,
            phase_registry=PhaseRegistry(),
            provider_registry=AgentProviderRegistry(),
            **kwargs,
        )
    if expected_error is LaunchRefusedError:
        assert isinstance(exc_info.value, LaunchRefusedError)
        assert exc_info.value.reason is LaunchRefusalReason.UNSAFE_TARGET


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

    with pytest.raises(LaunchRefusedError, match="missing or non-directory checkout") as exc_info:
        make_prepared_launch(tmp_path / rel_path, {"DeterministicPhase": OkPhase})
    assert exc_info.value.reason is LaunchRefusalReason.UNSAFE_TARGET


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
    """Authorized replacement must preserve prior run state and release ownership on failed or cancelled preflight."""
    from ddev.ai.runtime.resources import RunResources

    class UnusedPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            raise AssertionError("Phase must not run when preflight does not succeed")

    flow = _deterministic_flow()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    run_dir.mkdir(parents=True)
    prior_file = run_dir / "keep.txt"
    prior_file.write_text("previous run", encoding="utf-8")

    snapshot = inspect_run_target(flow, repo_root=tmp_path)
    assert snapshot.state is RunTargetState.UNRECOGNIZED
    prepared = make_prepared_launch(
        tmp_path,
        {"DeterministicPhase": UnusedPhase},
        intent=LaunchIntent.replace(snapshot),
    )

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
    # Checkout ownership must be released so a subsequent launch is not blocked.
    with checkout_lock(tmp_path):
        pass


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
        intent=LaunchIntent.resume(),
        resume_config=ResumeConfiguration(flow=first_launch.flow, registry=provider_registry, selection=saved),
    )
    outcome2 = await run_flow(resume_launch, grace_period=0.05)
    assert outcome2.status is RunOutcomeStatus.SUCCEEDED
    assert executions == ["first", "second", "second"]
    assert marker.read_text(encoding="utf-8") == "from-first-run"
    checkpoints = CheckpointManager(resume_launch.run_paths).read()
    assert checkpoints["first"].status is CheckpointStatus.SUCCESS
    assert checkpoints["second"].status is CheckpointStatus.SUCCESS

    # 3. Authorized replacement launch: clears previous marker, initializes once, and runs both phases again.
    open_calls = 0
    original_open = PhaseOrchestrator._open_run_directory

    def tracked_open(self: PhaseOrchestrator) -> None:
        nonlocal open_calls
        open_calls += 1
        original_open(self)

    monkeypatch.setattr(PhaseOrchestrator, "_open_run_directory", tracked_open)

    snapshot = inspect_run_target(first_launch.flow, repo_root=tmp_path)
    assert snapshot.state is RunTargetState.COMPLETED
    fresh_launch = make_prepared_launch(
        tmp_path,
        phase_classes,
        name="Two Step",
        phases=phases,
        provider_registry=provider_registry,
        intent=LaunchIntent.replace(snapshot),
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
    cancel_checkout = tmp_path / "cancel-checkout"
    cancel_checkout.mkdir()
    cancel_launch = make_prepared_launch(cancel_checkout, {"DeterministicPhase": BlockingNoticePhase})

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

    with pytest.raises(LaunchRefusedError) as exc_info:
        await run_flow(prepared, grace_period=0.05)

    assert exc_info.value.reason is LaunchRefusalReason.UNSAFE_TARGET
    assert keep.read_text(encoding="utf-8") == "preserve me"


@pytest.mark.parametrize("target_kind", ["absent", "empty"], ids=["absent-target", "empty-target"])
async def test_fresh_only_launch_proceeds_for_absent_or_empty_target(tmp_path: Path, target_kind: str):
    """A fresh-only launch succeeds in an idle checkout when the target directory is absent or empty."""
    flow = _deterministic_flow()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    if target_kind == "empty":
        run_dir.mkdir(parents=True)

    snapshot = inspect_run_target(flow, repo_root=tmp_path)
    assert snapshot.state is (RunTargetState.ABSENT if target_kind == "absent" else RunTargetState.EMPTY)
    assert snapshot.is_occupied is False

    prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": OkPhase}, intent=LaunchIntent.fresh_only())
    outcome = await run_flow(prepared, grace_period=0.05)

    assert outcome.status is RunOutcomeStatus.SUCCEEDED
    assert prepared.run_paths.checkpoints_file.is_file()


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
    flow = _two_step_flow("Resume Redirect Flow")
    prepared = make_prepared_launch(
        tmp_path,
        {"FirstPhase": OkPhase, "SecondPhase": OkPhase},
        name="Resume Redirect Flow",
        phases=[("first", "FirstPhase", []), ("second", "SecondPhase", ["first"])],
        provider_registry=provider_registry,
        intent=LaunchIntent.resume(),
        resume_config=ResumeConfiguration(flow=flow, registry=provider_registry, selection=saved),
    )
    _write_checkpoint_phases(prepared.run_paths.root, ("first",))
    (prepared.run_paths.root / "orig.txt").write_text("original", encoding="utf-8")
    backup = tmp_path / "orig-backup"

    if target_kind == "outside":
        target = tmp_path_factory.mktemp("outside-resume")
    else:
        target = ai_runs_dir(tmp_path) / "other-flow-1234"
        target.mkdir(parents=True)
        (target / "checkpoints.yaml").write_text("step_one:\n  status: success\n", encoding="utf-8")
    (target / "keep.txt").write_text("untouched", encoding="utf-8")
    expected_target_contents = {p.name: p.read_bytes() for p in target.iterdir()}

    redirected = False
    reads_after_redirect = 0
    preflight_calls = 0

    def redirect_run_dir() -> None:
        nonlocal redirected
        prepared.run_paths.root.rename(backup)
        prepared.run_paths.root.symlink_to(target, target_is_directory=True)
        redirected = True

    original_read = CheckpointManager.read
    original_prepare = RunResources.prepare

    def tracked_read(self: CheckpointManager) -> Any:
        nonlocal reads_after_redirect
        if redirected:
            reads_after_redirect += 1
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
        with pytest.raises(LaunchRefusedError) as exc_info:
            await run_flow(prepared, grace_period=0.05)

    assert exc_info.value.reason is LaunchRefusalReason.UNSAFE_TARGET
    assert reads_after_redirect == 0
    assert preflight_calls == (0 if redirect_when == "before-run" else 1)
    assert (backup / "orig.txt").read_text(encoding="utf-8") == "original"
    assert {p.name: p.read_bytes() for p in target.iterdir()} == expected_target_contents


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


def _two_step_flow(name: str = "Two Step") -> ResolvedFlow:
    return _deterministic_flow(
        name=name,
        phases=[("first", "FirstPhase", []), ("second", "SecondPhase", ["first"])],
    )


def _write_checkpoint_phases(run_dir: Path, phases: tuple[str, ...]) -> None:
    """Write minimal valid success checkpoint entries for *phases* into *run_dir*."""
    from ddev.ai.runtime.run_paths import RunPaths

    run_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        f"{phase}:\n"
        "  status: success\n"
        "  started_at: '2026-01-01T00:00:00'\n"
        "  finished_at: '2026-01-01T00:01:00'\n"
        "  tokens:\n"
        "    total_input: 1\n"
        "    total_output: 1\n"
        f"  memory_path: {phase}_memory.md\n"
        for phase in phases
    ]
    RunPaths(run_dir).checkpoints_file.write_text("".join(lines), encoding="utf-8")


@pytest.mark.parametrize(
    ("occupied_kind", "expected_state"),
    [
        pytest.param("partial", RunTargetState.PARTIAL, id="partial-run"),
        pytest.param("completed", RunTargetState.COMPLETED, id="completed-run"),
        pytest.param("unrecognized", RunTargetState.UNRECOGNIZED, id="unrecognized-nonempty"),
        pytest.param("unreadable", None, id="unreadable-artifact"),
    ],
)
async def test_fresh_only_launch_blocks_occupied_targets_before_authentication(
    tmp_path: Path,
    monkeypatch,
    occupied_kind: str,
    expected_state: RunTargetState | None,
):
    """Fresh-only launches refuse occupied targets before auth without opening saved files, leaving state intact."""
    from ddev.ai.runtime.resources import RunResources

    auth_called = False

    async def fail_if_auth_called(self, *args: Any, **kwargs: Any) -> Any:
        nonlocal auth_called
        auth_called = True
        raise AssertionError("Authentication/preflight must not run for a refused launch")

    monkeypatch.setattr(RunResources, "prepare", fail_if_auth_called)

    flow = _two_step_flow()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    run_dir.mkdir(parents=True)
    saved_note = run_dir / "saved.txt"
    saved_note.write_text("keep-intact", encoding="utf-8")

    if occupied_kind == "partial":
        _write_checkpoint_phases(run_dir, ("first",))
    elif occupied_kind == "completed":
        _write_checkpoint_phases(run_dir, ("first", "second"))

    if expected_state is not None:
        snapshot = inspect_run_target(flow, repo_root=tmp_path)
        assert snapshot.state is expected_state
        assert snapshot.is_occupied is True
    else:
        original_open = Path.open

        def deny_saved_open(self: Path, *args: Any, **kwargs: Any) -> Any:
            if self == saved_note:
                raise PermissionError(f"Permission denied: {self}")
            return original_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny_saved_open)

    prepared = make_prepared_launch(
        tmp_path,
        {"FirstPhase": OkPhase, "SecondPhase": OkPhase},
        name="Two Step",
        phases=[("first", "FirstPhase", []), ("second", "SecondPhase", ["first"])],
        intent=LaunchIntent.fresh_only(),
    )

    with pytest.raises(LaunchRefusedError) as exc_info:
        await run_flow(prepared, grace_period=0.05)

    assert exc_info.value.reason is LaunchRefusalReason.RUN_EXISTS
    assert exc_info.value.run_dir == run_dir
    assert auth_called is False
    if expected_state is not None:
        assert saved_note.read_text(encoding="utf-8") == "keep-intact"


async def test_concurrent_same_checkout_launches_block_even_for_different_flows(tmp_path: Path, monkeypatch):
    """A second launch in the same checkout fails promptly with CHECKOUT_BUSY before auth, even for another flow."""
    from ddev.ai.runtime.resources import RunResources

    started = asyncio.Event()
    release = asyncio.Event()

    class BlockingPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            started.set()
            await release.wait()
            return PhaseOutcome(memory_text="done")

    prepared_a = make_prepared_launch(tmp_path, {"BlockingPhase": BlockingPhase}, name="Flow A")
    prepared_b = make_prepared_launch(
        tmp_path, {"BlockingPhase": BlockingPhase}, name="Flow B", runtime_variables={"integration": "beta"}
    )

    task_a = asyncio.create_task(run_flow(prepared_a, grace_period=0.05))
    await started.wait()

    auth_called_for_b = False
    original_prepare = RunResources.prepare

    async def spy_prepare(self, *args: Any, **kwargs: Any) -> Any:
        nonlocal auth_called_for_b
        auth_called_for_b = True
        return await original_prepare(self, *args, **kwargs)

    monkeypatch.setattr(RunResources, "prepare", spy_prepare)

    with pytest.raises(LaunchRefusedError) as exc_info:
        await run_flow(prepared_b, grace_period=0.05)

    assert exc_info.value.reason is LaunchRefusalReason.CHECKOUT_BUSY
    assert auth_called_for_b is False
    assert not prepared_b.run_paths.root.exists()

    release.set()
    outcome_a = await task_a
    assert outcome_a.status is RunOutcomeStatus.SUCCEEDED

    # After A finishes and releases ownership, B can now proceed.
    outcome_b = await run_flow(prepared_b, grace_period=0.05)
    assert outcome_b.status is RunOutcomeStatus.SUCCEEDED


async def test_cross_process_checkout_lock_blocks_second_process_and_releases_on_exit(tmp_path: Path):
    """Exclusive checkout ownership blocks concurrent OS processes and releases once the holder exits."""
    holder_script = """
import sys
from pathlib import Path
from ddev.cli.meta.ai.launch import checkout_lock

repo_root = Path(sys.argv[1])
with checkout_lock(repo_root):
    print("LOCKED", flush=True)
    sys.stdin.readline()
"""
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_script, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "LOCKED"

        # Removing ignored files under .ddev/ must not unlink the active checkout lock.
        import shutil

        run_root = ai_runs_dir(tmp_path)
        (run_root / "stale-run").mkdir(parents=True, exist_ok=True)
        (run_root / "stale-run" / "saved.txt").write_text("old", encoding="utf-8")
        if sys.platform == "win32":
            shutil.rmtree(run_root)
        else:
            (tmp_path / ".ddev" / CHECKOUT_LOCK_FILENAME).write_text("ignored", encoding="utf-8")
            shutil.rmtree(tmp_path / ".ddev")
        run_root.mkdir(parents=True, exist_ok=True)

        prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": OkPhase})

        with pytest.raises(LaunchRefusedError) as exc_info:
            await run_flow(prepared, grace_period=0.05)
        assert exc_info.value.reason is LaunchRefusalReason.CHECKOUT_BUSY
    finally:
        if holder.stdin is not None:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.stdin.close()
        holder.wait(timeout=10)
        assert holder.returncode == 0

    # After the external process releases the lock, this process can launch.
    outcome = await run_flow(prepared, grace_period=0.05)
    assert outcome.status is RunOutcomeStatus.SUCCEEDED


async def test_separate_checkouts_proceed_independently(tmp_path: Path):
    """Concurrent launches targeting distinct checkouts run simultaneously without blocking each other."""
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    checkout_a.mkdir()
    checkout_b.mkdir()

    both_running = asyncio.Event()
    running_count = 0

    class BarrierPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            nonlocal running_count
            running_count += 1
            if running_count == 2:
                both_running.set()
            await asyncio.wait_for(both_running.wait(), timeout=2.0)
            return PhaseOutcome(memory_text="done")

    prepared_a = make_prepared_launch(checkout_a, {"BarrierPhase": BarrierPhase}, name="Shared Flow")
    prepared_b = make_prepared_launch(
        checkout_b, {"BarrierPhase": BarrierPhase}, name="Shared Flow", runtime_variables={"integration": "beta"}
    )

    outcome_a, outcome_b = await asyncio.gather(
        run_flow(prepared_a, grace_period=0.05),
        run_flow(prepared_b, grace_period=0.05),
    )

    assert outcome_a.status is RunOutcomeStatus.SUCCEEDED
    assert outcome_b.status is RunOutcomeStatus.SUCCEEDED
    assert prepared_a.run_paths.checkpoints_file.is_file()
    assert prepared_b.run_paths.checkpoints_file.is_file()


@pytest.mark.parametrize(
    "termination",
    ["success", "failure", "cancellation"],
    ids=["success", "failure", "cancellation"],
)
async def test_checkout_ownership_held_through_cleanup_and_released_after(
    tmp_path: Path,
    monkeypatch,
    termination: str,
):
    """Checkout lock remains held while resources.close() runs and is released only after cleanup completes."""
    from ddev.ai.runtime.resources import RunResources

    phase_started = asyncio.Event()
    cleanup_entered = asyncio.Event()
    allow_cleanup_finish = asyncio.Event()
    busy_during_cleanup = False

    class ControlledPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            phase_started.set()
            if termination == "failure":
                raise RuntimeError("boom")
            if termination == "cancellation":
                await asyncio.sleep(5)
            return PhaseOutcome(memory_text="ok")

    original_close = RunResources.close

    async def slow_close(self) -> None:
        nonlocal busy_during_cleanup
        cleanup_entered.set()
        try:
            with checkout_lock(tmp_path):
                pass
        except LaunchRefusedError as error:
            busy_during_cleanup = error.reason is LaunchRefusalReason.CHECKOUT_BUSY
        await allow_cleanup_finish.wait()
        await original_close(self)

    monkeypatch.setattr(RunResources, "close", slow_close)

    prepared = make_prepared_launch(tmp_path, {"ControlledPhase": ControlledPhase})

    task = asyncio.create_task(run_flow(prepared, grace_period=0.05))
    await phase_started.wait()
    if termination == "cancellation":
        task.cancel()
    await cleanup_entered.wait()
    assert busy_during_cleanup is True

    allow_cleanup_finish.set()
    if termination == "cancellation":
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        outcome = await task
        expected = RunOutcomeStatus.SUCCEEDED if termination == "success" else RunOutcomeStatus.FAILED
        assert outcome.status is expected

    # Immediately after cleanup completes, exclusive ownership is released.
    with checkout_lock(tmp_path):
        pass


@pytest.mark.parametrize(
    ("timing", "mutation"),
    [
        pytest.param("before-launch", "modify", id="modified-before-launch"),
        pytest.param("before-launch", "add", id="added-before-launch"),
        pytest.param("before-launch", "delete", id="deleted-before-launch"),
        pytest.param("during-preflight", "modify", id="modified-during-preflight"),
        pytest.param("during-preflight", "symlink", id="redirected-during-preflight"),
    ],
)
async def test_stale_replacement_consent_or_preflight_tampering_refuses_without_reset(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch,
    timing: str,
    mutation: str,
):
    """If the reviewed replacement target changes before launch or during preflight, refuse without deleting state."""
    from ddev.ai.runtime.resources import RunResources

    flow = _deterministic_flow()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    run_dir.mkdir(parents=True)
    saved_file = run_dir / "state.txt"
    saved_file.write_text("aaa", encoding="utf-8")

    snapshot = inspect_run_target(flow, repo_root=tmp_path)
    assert snapshot.state is RunTargetState.UNRECOGNIZED

    outside = tmp_path_factory.mktemp("outside")
    outside_keep = outside / "keep.txt"
    outside_keep.write_text("external", encoding="utf-8")

    def apply_mutation() -> None:
        if mutation == "modify":
            # Same byte length catches implementations that only check file size/existence.
            saved_file.write_text("bbb", encoding="utf-8")
        elif mutation == "add":
            (run_dir / "extra.txt").write_text("new", encoding="utf-8")
        elif mutation == "delete":
            saved_file.unlink()
        elif mutation == "symlink":
            saved_file.unlink()
            run_dir.rmdir()
            run_dir.symlink_to(outside, target_is_directory=True)

    prepared = make_prepared_launch(
        tmp_path,
        {"DeterministicPhase": OkPhase},
        intent=LaunchIntent.replace(snapshot),
    )

    if timing == "before-launch":
        apply_mutation()
    else:
        original_prepare = RunResources.prepare

        async def mutating_prepare(self, *args: Any, **kwargs: Any) -> Any:
            result = await original_prepare(self, *args, **kwargs)
            apply_mutation()
            return result

        monkeypatch.setattr(RunResources, "prepare", mutating_prepare)

    with pytest.raises(LaunchRefusedError) as exc_info:
        await run_flow(prepared, grace_period=0.05)

    expected_reason = (
        LaunchRefusalReason.UNSAFE_TARGET if mutation == "symlink" else LaunchRefusalReason.STALE_REPLACEMENT
    )
    assert exc_info.value.reason is expected_reason
    if mutation == "modify":
        assert saved_file.read_text(encoding="utf-8") == "bbb"
    elif mutation == "add":
        assert (run_dir / "extra.txt").read_text(encoding="utf-8") == "new"
    elif mutation == "symlink":
        assert outside_keep.read_text(encoding="utf-8") == "external"
    # Ownership is released after the refusal.
    with checkout_lock(tmp_path):
        pass


@pytest.mark.parametrize(
    "io_error",
    [
        pytest.param(PermissionError("permission denied"), id="permission-error"),
        pytest.param(FileNotFoundError("vanished mid-scan"), id="file-vanished"),
    ],
)
def test_inspect_run_target_turns_io_errors_into_controlled_refusal(tmp_path: Path, monkeypatch, io_error: OSError):
    """Inspection I/O failures while fingerprinting a reviewed target raise LaunchRefusedError, not raw OSError."""
    flow = _deterministic_flow()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    run_dir.mkdir(parents=True)
    artifact = run_dir / "artifact.txt"
    artifact.write_text("data", encoding="utf-8")

    original_open = Path.open

    def failing_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == artifact:
            raise io_error
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)

    with pytest.raises(LaunchRefusedError) as exc_info:
        inspect_run_target(flow, repo_root=tmp_path)

    assert exc_info.value.reason is LaunchRefusalReason.UNSAFE_TARGET
    assert exc_info.value.run_dir == run_dir


@pytest.mark.parametrize(
    "scenario",
    ["disappeared-before-launch", "disappeared-during-preflight", "completed-run"],
    ids=["disappeared-before-launch", "disappeared-during-preflight", "completed-run"],
)
async def test_resume_refuses_non_resumable_target_without_starting_from_scratch(
    tmp_path: Path, monkeypatch, scenario: str
):
    """Resume refuses with NOT_RESUMABLE if saved checkpoints vanish or are already complete, never restarting fresh."""
    import shutil

    from ddev.ai.runtime.resources import RunResources

    phase_ran = False
    auth_called = False

    class NeverRunPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            nonlocal phase_ran
            phase_ran = True
            return PhaseOutcome(memory_text="should not run")

    flow = _two_step_flow("Resume Guard Flow")
    provider_registry, _ = _provider_registry()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    _write_checkpoint_phases(run_dir, ("first", "second") if scenario == "completed-run" else ("first",))

    # Simulate legacy resolve_resume returning selection=None when model_selection.yaml is absent.
    prepared = make_prepared_launch(
        tmp_path,
        {"FirstPhase": NeverRunPhase, "SecondPhase": NeverRunPhase},
        name="Resume Guard Flow",
        phases=[("first", "FirstPhase", []), ("second", "SecondPhase", ["first"])],
        provider_registry=provider_registry,
        intent=LaunchIntent.resume(),
        resume_config=ResumeConfiguration(flow=flow, registry=provider_registry, selection=None),
    )

    original_prepare = RunResources.prepare

    async def tracked_prepare(self, *args: Any, **kwargs: Any) -> Any:
        nonlocal auth_called
        auth_called = True
        result = await original_prepare(self, *args, **kwargs)
        if scenario == "disappeared-during-preflight":
            shutil.rmtree(run_dir)
        return result

    monkeypatch.setattr(RunResources, "prepare", tracked_prepare)

    if scenario == "disappeared-before-launch":
        shutil.rmtree(run_dir)

    with pytest.raises(LaunchRefusedError) as exc_info:
        await run_flow(prepared, grace_period=0.05)

    assert exc_info.value.reason is LaunchRefusalReason.NOT_RESUMABLE
    assert auth_called is (scenario == "disappeared-during-preflight")
    assert phase_ran is False
    if scenario != "completed-run":
        assert not run_dir.exists()
    with checkout_lock(tmp_path):
        pass


async def test_resume_preserves_valid_partial_legacy_run_without_model_selection(tmp_path: Path):
    """A partial legacy run without model_selection.yaml passes resume authorization and skips completed phases."""
    from ddev.ai.runtime.run_paths import RunPaths

    executions: list[str] = []

    class RecordingPhase(Phase):
        async def execute(self, context: dict[str, Any]) -> PhaseOutcome:
            executions.append(self._phase_id)
            return PhaseOutcome(memory_text=f"done-{self._phase_id}")

    flow = _two_step_flow("Legacy Resume Flow")
    provider_registry, _ = _provider_registry()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    _write_checkpoint_phases(run_dir, ("first",))
    prior_note = run_dir / "legacy.txt"
    prior_note.write_text("from-legacy-run", encoding="utf-8")
    assert not RunPaths(run_dir).model_selection_file.exists()

    prepared = make_prepared_launch(
        tmp_path,
        {"FirstPhase": RecordingPhase, "SecondPhase": RecordingPhase},
        name="Legacy Resume Flow",
        phases=[("first", "FirstPhase", []), ("second", "SecondPhase", ["first"])],
        provider_registry=provider_registry,
        intent=LaunchIntent.resume(),
        resume_config=ResumeConfiguration(flow=flow, registry=provider_registry, selection=None),
    )

    outcome = await run_flow(prepared, grace_period=0.05)

    assert outcome.status is RunOutcomeStatus.SUCCEEDED
    assert executions == ["second"]
    assert prior_note.read_text(encoding="utf-8") == "from-legacy-run"


def test_launch_intent_and_prepared_launch_invariants(tmp_path: Path):
    """Supported constructors reject unsupported modes, mismatched snapshots, and resume without ResumeConfiguration."""
    from dataclasses import replace

    with pytest.raises(ValueError, match="replacement_snapshot"):
        LaunchIntent(LaunchMode.REPLACE)
    with pytest.raises(ValueError, match="Unsupported launch mode"):
        LaunchIntent("bogus")  # type: ignore[arg-type]

    snapshot = inspect_run_target(_deterministic_flow(), repo_root=tmp_path)
    with pytest.raises(ValueError, match="only valid for mode='replace'"):
        LaunchIntent(LaunchMode.FRESH_ONLY, snapshot)

    valid = make_prepared_launch(tmp_path, {"DeterministicPhase": OkPhase})
    with pytest.raises(ValueError, match="without a resolved ResumeConfiguration"):
        replace(valid, intent=LaunchIntent.resume(), resume=None)


def test_prepare_flow_launch_rejects_mismatched_resume_flow_name(tmp_path: Path):
    """Resume preparation rejects a ResumeConfiguration belonging to a different flow name."""
    provider_registry, _ = _provider_registry()
    saved = RunModelSelection(route=RunRoute(Route.DIRECT, Route.DIRECT), agents={})
    other_flow = _deterministic_flow(name="Other Flow")

    with pytest.raises(ValueError, match="does not match launch flow"):
        prepare_flow_launch(
            _deterministic_flow(name="Requested Flow"),
            repo_root=tmp_path,
            phase_registry=PhaseRegistry(),
            provider_registry=provider_registry,
            runtime_variables={"integration": "acme"},
            intent=LaunchIntent.resume(),
            resume_config=ResumeConfiguration(flow=other_flow, registry=provider_registry, selection=saved),
        )


def test_path_validation_permission_error_returns_unsafe_target(tmp_path: Path, monkeypatch):
    """PermissionError while checking run paths translates to LaunchRefusedError(UNSAFE_TARGET) with cause."""
    flow = _deterministic_flow()
    run_root = ai_runs_dir(tmp_path.resolve())
    original_is_symlink = Path.is_symlink

    def deny_run_root(self: Path) -> bool:
        if self == run_root:
            raise PermissionError(f"Permission denied: {self}")
        return original_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", deny_run_root)

    with pytest.raises(LaunchRefusedError, match="Cannot safely inspect checkout paths") as exc_info:
        inspect_run_target(flow, repo_root=tmp_path)
    assert exc_info.value.reason is LaunchRefusalReason.UNSAFE_TARGET
    assert isinstance(exc_info.value.__cause__, PermissionError)


async def test_replacement_refuses_when_already_hashed_file_changes_during_final_verification(
    tmp_path: Path, monkeypatch
):
    """Mutating an already-hashed file while the next file is hashed during final verification stops reset."""
    from ddev.ai.runtime.orchestrator import PhaseOrchestrator

    flow = _deterministic_flow()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    run_dir.mkdir(parents=True)
    file_a = run_dir / "a.txt"
    file_b = run_dir / "b.txt"
    file_a.write_text("original-a", encoding="utf-8")
    file_b.write_text("original-b", encoding="utf-8")

    snapshot = inspect_run_target(flow, repo_root=tmp_path)
    prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": OkPhase}, intent=LaunchIntent.replace(snapshot))

    open_dir_called = False
    original_open_dir = PhaseOrchestrator._open_run_directory

    def tracked_open_dir(self: PhaseOrchestrator) -> None:
        nonlocal open_dir_called
        open_dir_called = True
        original_open_dir(self)

    monkeypatch.setattr(PhaseOrchestrator, "_open_run_directory", tracked_open_dir)

    b_opens = 0
    original_open = Path.open

    def mutate_a_on_final_scan(self: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal b_opens
        if self == file_b:
            b_opens += 1
            # First b.txt open is pre-auth authorization; second is the final pre-reset verification.
            if b_opens == 2:
                file_a.write_text("edited-mid-scan!", encoding="utf-8")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", mutate_a_on_final_scan)

    with pytest.raises(LaunchRefusedError, match="changed during verification") as exc_info:
        await run_flow(prepared, grace_period=0.05)

    assert exc_info.value.reason is LaunchRefusalReason.STALE_REPLACEMENT
    assert open_dir_called is False
    assert file_a.read_text(encoding="utf-8") == "edited-mid-scan!"
    assert file_b.read_text(encoding="utf-8") == "original-b"


async def test_cancelling_replacement_scan_drains_worker_thread_before_releasing_checkout_lock(
    tmp_path: Path, monkeypatch
):
    """Cancelling an off-loop scan drains the worker thread under lock and ignores late scan errors."""
    import threading

    from ddev.cli.meta.ai import checkout as checkout_module

    flow = _deterministic_flow()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    run_dir.mkdir(parents=True)
    saved = run_dir / "keep.txt"
    saved.write_text("preserve", encoding="utf-8")

    snapshot = inspect_run_target(flow, repo_root=tmp_path)
    prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": OkPhase}, intent=LaunchIntent.replace(snapshot))

    scan_entered = threading.Event()
    cancel_seen = threading.Event()
    release_scan = threading.Event()

    def blocking_hash(path: Path, cancel_event: threading.Event | None) -> str:
        scan_entered.set()
        assert cancel_event is not None
        if cancel_event.wait(timeout=5):
            cancel_seen.set()
        assert release_scan.wait(timeout=5)
        raise LaunchRefusedError(LaunchRefusalReason.UNSAFE_TARGET, "late scan error")

    monkeypatch.setattr(checkout_module, "_hash_file_chunks", blocking_hash)

    task = asyncio.create_task(run_flow(prepared, grace_period=0.05))
    try:
        assert await asyncio.to_thread(scan_entered.wait, 5) is True
        task.cancel()
        assert await asyncio.to_thread(cancel_seen.wait, 5) is True
        # Second cancellation while draining must still wait for the worker thread.
        task.cancel()
        await asyncio.sleep(0)

        assert not task.done()
        with pytest.raises(LaunchRefusedError) as busy_exc:
            with checkout_lock(tmp_path):
                pass
        assert busy_exc.value.reason is LaunchRefusalReason.CHECKOUT_BUSY
    finally:
        release_scan.set()

    with pytest.raises(asyncio.CancelledError) as cancel_exc:
        await task
    assert task.cancelled() is True
    assert isinstance(cancel_exc.value.__cause__, LaunchRefusedError)
    assert cancel_exc.value.__cause__.reason is LaunchRefusalReason.UNSAFE_TARGET
    assert saved.read_text(encoding="utf-8") == "preserve"
    with checkout_lock(tmp_path):
        pass


async def test_stop_requested_during_final_verification_cancels_without_resetting_run_dir(tmp_path: Path, monkeypatch):
    """A shutdown signal raised while final replacement verification completes must cancel without resetting."""
    import signal

    from ddev.ai.runtime.orchestrator import PhaseOrchestrator
    from ddev.cli.meta.ai import checkout as checkout_module

    flow = _deterministic_flow()
    run_dir = ai_runs_dir(tmp_path) / flow_slug(flow)
    run_dir.mkdir(parents=True)
    keep = run_dir / "keep.txt"
    keep.write_text("preserve-on-stop", encoding="utf-8")

    snapshot = inspect_run_target(flow, repo_root=tmp_path)
    prepared = make_prepared_launch(tmp_path, {"DeterministicPhase": OkPhase}, intent=LaunchIntent.replace(snapshot))

    created: list[PhaseOrchestrator] = []
    original_build = launch_module.build_orchestrator

    def capturing_build(*args: Any, **kwargs: Any) -> PhaseOrchestrator:
        orch = original_build(*args, **kwargs)
        created.append(orch)
        return orch

    loop = asyncio.get_running_loop()
    hash_calls = 0
    original_hash_file = checkout_module._hash_file_chunks

    def signal_on_final_scan(path: Path, cancel_event: Any) -> str:
        nonlocal hash_calls
        hash_calls += 1
        result = original_hash_file(path, cancel_event)
        if hash_calls == 2:
            loop.call_soon_threadsafe(created[0].on_shutdown_signal, signal.SIGINT)
        return result

    monkeypatch.setattr(launch_module, "build_orchestrator", capturing_build)
    monkeypatch.setattr(checkout_module, "_hash_file_chunks", signal_on_final_scan)

    outcome = await run_flow(prepared, grace_period=0.05)

    assert outcome.status is RunOutcomeStatus.CANCELLED
    assert keep.read_text(encoding="utf-8") == "preserve-on-stop"
    with checkout_lock(tmp_path):
        pass


def test_checkout_lock_setup_permission_error_raises_unsafe_target_and_releases_checkout(tmp_path: Path, monkeypatch):
    """Setup OSError while opening the platform lock target translates to UNSAFE_TARGET and releases state."""
    import os

    from ddev.cli.meta.ai.checkout import checkout_lock_path

    expected_target = checkout_lock_path(tmp_path.resolve()) if sys.platform == "win32" else tmp_path.resolve()
    original_open = os.open

    def deny_lock_open(path: Any, flags: int, mode: int = 0o777) -> int:
        if Path(path) == expected_target:
            raise PermissionError(f"Permission denied: {path}")
        return original_open(path, flags, mode)

    monkeypatch.setattr(os, "open", deny_lock_open)

    with pytest.raises(LaunchRefusedError, match="unsafe checkout lock path") as exc_info:
        with checkout_lock(tmp_path):
            pass
    assert exc_info.value.reason is LaunchRefusalReason.UNSAFE_TARGET
    assert isinstance(exc_info.value.__cause__, PermissionError)

    monkeypatch.undo()
    with checkout_lock(tmp_path):
        pass


def test_windows_os_lock_distinguishes_contention_from_io_errors(tmp_path: Path, monkeypatch):
    """Windows lock acquisition maps only locking contention to CHECKOUT_BUSY and other OSErrors to UNSAFE_TARGET."""
    import errno
    import os
    from types import SimpleNamespace

    from ddev.cli.meta.ai import checkout as checkout_module

    def fake_locking(err: int):
        def _lock(_fd: int, _mode: int, _nbytes: int) -> None:
            raise OSError(err, "simulated")

        return _lock

    monkeypatch.setattr(checkout_module.sys, "platform", "win32")
    monkeypatch.setattr(os, "lseek", lambda _fd, _pos, _how: 0)

    monkeypatch.setattr(
        checkout_module, "msvcrt", SimpleNamespace(LK_NBLCK=1, locking=fake_locking(errno.EIO)), raising=False
    )
    with pytest.raises(LaunchRefusedError) as io_exc:
        checkout_module._acquire_os_lock(0, tmp_path)
    assert io_exc.value.reason is LaunchRefusalReason.UNSAFE_TARGET
    assert isinstance(io_exc.value.__cause__, OSError)
    assert io_exc.value.__cause__.errno == errno.EIO

    monkeypatch.setattr(
        checkout_module, "msvcrt", SimpleNamespace(LK_NBLCK=1, locking=fake_locking(errno.EACCES)), raising=False
    )
    with pytest.raises(LaunchRefusedError) as busy_exc:
        checkout_module._acquire_os_lock(0, tmp_path)
    assert busy_exc.value.reason is LaunchRefusalReason.CHECKOUT_BUSY
