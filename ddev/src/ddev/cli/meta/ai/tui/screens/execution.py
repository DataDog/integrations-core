# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""ExecutionScreen — live execution view with a pipeline graph and per-phase drill-down logs."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from textual import events, on, work
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import Button, Static
from textual.worker import Worker

from ddev.ai.config.models import ResolvedFlow, RuntimeVariables
from ddev.ai.phases.notices import AfterGoalCheck, BeforeGoalCheck, PhaseErrored, PhaseFinished, PhaseStarted
from ddev.ai.react.notices import (
    AgentBeforeSend,
    AgentErrored,
    AgentFinished,
    AgentResponded,
    AgentStarted,
    BeforeCompact,
    ContextCleared,
    ToolCalled,
)
from ddev.ai.react.process import TOOL_RESULTS_SENTINEL
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.errors import CredentialRefreshError
from ddev.ai.runtime.gateway_auth import LOGIN_INTERRUPTED_NOTE
from ddev.ai.runtime.model_selection import SavedSelectionError
from ddev.ai.runtime.notices import (
    GatewayLoginInterrupted,
    GatewayLoginPending,
    GatewayPreflightFinished,
    ModelSelectionWarning,
    ModelsSelected,
    RouteSelected,
    RunErrored,
    RunTimedOut,
)
from ddev.cli.meta.ai.rendering import (
    render_agent_error_line,
    render_agent_finish_line,
    render_agent_start_header,
    render_agent_tools_line,
    render_compact_notice,
    render_context_cleared_notice,
    render_phase_error_line,
    render_prompt_panel,
    render_response_header,
    render_response_text,
    render_tool_call_line,
    render_tool_result_line,
    render_web_fetch_line,
    render_web_search_line,
)
from ddev.cli.meta.ai.tui.app import OrchestratorLike
from ddev.cli.meta.ai.tui.messages import ExecutionFailed, NoticeMessage
from ddev.cli.meta.ai.tui.runs import ai_runs_dir, flow_slug, resume_completed_phases
from ddev.cli.meta.ai.tui.screens.base import TogoScreen
from ddev.cli.meta.ai.tui.screens.credential_refresh_modal import CredentialRefreshModal
from ddev.cli.meta.ai.tui.screens.phase_config import PhaseConfigScreen
from ddev.cli.meta.ai.tui.screens.phase_error_modal import PhaseErrorModal
from ddev.cli.meta.ai.tui.screens.phase_log import Activity, PhaseLogEntry, PhaseLogScreen
from ddev.cli.meta.ai.tui.status import ExecutionStatus, RunStatus
from ddev.cli.meta.ai.tui.widgets.pipeline_graph import PhaseSelected, PipelineGraph

if TYPE_CHECKING:
    from ddev.ai.agent.types import ToolCall
    from ddev.ai.config.engine import ResumeConfiguration
    from ddev.ai.runtime.orchestrator import PhaseOrchestrator


OrchestratorBuilder = Callable[[RunEvents], OrchestratorLike]

BANNER_ERROR_MAX_CHARS = 200


def _tool_activity_text(tool_calls: list[ToolCall]) -> str:
    names = ", ".join(dict.fromkeys(tool_call.name for tool_call in tool_calls))
    noun = "tool" if len(tool_calls) == 1 else "tools batch"
    return f"running {noun} ({names})"


class ExecutionScreen(TogoScreen):
    """Live execution screen: pipeline graph plus per-phase drill-down logs."""

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("ctrl+c", "copy_or_cancel_run", "Copy / Cancel"),
    ]

    def __init__(
        self,
        flow: ResolvedFlow,
        runtime_variables: RuntimeVariables | None = None,
        resume: bool = False,
        runs_dir: Path | None = None,
        orchestrator_builder: OrchestratorBuilder | None = None,
        *,
        resume_config: ResumeConfiguration | None = None,
    ) -> None:
        super().__init__()
        self.flow = flow
        self.runtime_variables = runtime_variables
        self.resume = resume
        self._resume_config = resume_config
        self._runs_dir = runs_dir
        self._orchestrator_builder = orchestrator_builder
        self._togo_title = flow.name or "Execution"

        self._phase_statuses: dict[str, RunStatus] = {entry.phase: RunStatus.PENDING for entry in flow.flow}
        self._task_statuses: dict[tuple[str, str], RunStatus] = {
            (entry.phase, task.name): RunStatus.PENDING
            for entry in flow.flow
            for task in flow.phases[entry.phase].tasks
        }
        self._phase_logs: dict[str, list[PhaseLogEntry]] = {entry.phase: [] for entry in flow.flow}
        self._open_phase_log_screens: dict[str, list[PhaseLogScreen]] = {entry.phase: [] for entry in flow.flow}
        self._active_activities: dict[str, dict[str, Activity]] = {entry.phase: {} for entry in flow.flow}
        self._orchestrator: OrchestratorLike | None = None
        self._run_worker: Worker[None] | None = None
        self._phase_errors: dict[str, BaseException] = {}
        # Records every renderable produced by the run — used by tests and to
        # populate phase log screens opened after the fact.
        self._output_renders: list[PhaseLogEntry] = []
        self._output_write_count: int = 0

    def compose_body(self) -> Iterator[Widget]:
        error = Static("", id="execution-error", markup=False)
        error.display = False
        yield error
        startup_diagnostic = Static("", id="execution-startup-diagnostic", markup=False)
        startup_diagnostic.display = False
        yield startup_diagnostic
        pipeline = PipelineGraph(self.flow, self._phase_statuses, id="pipeline")
        pipeline.border_title = "Pipeline"
        yield pipeline

    async def on_mount(self) -> None:
        cancel_button = Button("X Cancel run", id="btn-cancel-run")
        cancel_button.display = False
        await self.query_one("#header-right-column").mount(cancel_button)
        self.togo_app.bridge_target = self
        self._login_interrupted = False
        if self.resume:
            runs_dir = self._runs_dir or ai_runs_dir(self.togo_app.ddev_app.repo.path)
            for phase_id in resume_completed_phases(self.flow, runs_dir):
                self._phase_statuses[phase_id] = RunStatus.DONE
                for task_phase, task_name in self._task_statuses:
                    if task_phase == phase_id:
                        self._task_statuses[(task_phase, task_name)] = RunStatus.DONE
        self._update_display()
        self.watch(self.togo_app, "execution_status", self._sync_cancel_button)
        self.togo_app.execution_status = ExecutionStatus.RUNNING
        self._transition_to_finishing_if_phases_done()
        self._run_worker = self._run_orchestrator()

    def on_unmount(self) -> None:
        self._cancel_run_worker()
        if self.togo_app.bridge_target is self:
            self.togo_app.gateway_login_pending = False
            self.togo_app.execution_status = ExecutionStatus.IDLE
            self.togo_app.bridge_target = self.togo_app

    def action_cancel_run(self) -> None:
        """Cancel the running orchestrator worker."""
        self._cancel_run_worker()

    def _cancel_run_worker(self) -> None:
        if self._run_worker is not None:
            self._run_worker.cancel()
        if self.togo_app.bridge_target is self and self.togo_app.execution_status.is_active:
            self.togo_app.execution_status = ExecutionStatus.IDLE

    def action_copy_or_cancel_run(self) -> None:
        if not self.copy_selection():
            self.action_cancel_run()

    def action_back(self) -> None:
        if self.togo_app.execution_status.is_active:
            self._confirm_cancel_run()
        else:
            self.app.pop_screen()

    def _sync_cancel_button(self, status: ExecutionStatus) -> None:
        self.query_one("#btn-cancel-run", Button).display = status.is_active
        self.set_class(status.is_active, "cancel-run-available")

    @on(Button.Pressed, "#btn-cancel-run")
    def confirm_cancel_from_button(self) -> None:
        if self.togo_app.execution_status.is_active:
            self._confirm_cancel_run()

    def _confirm_cancel_run(self) -> None:
        if self.app.screen is not self:
            return

        from ddev.cli.meta.ai.tui.screens.cancel_run_modal import CancelRunModal

        def on_dismiss(confirmed: bool) -> None:
            if confirmed:
                self.action_cancel_run()
                self.app.pop_screen()

        self.app.push_screen(CancelRunModal(), on_dismiss)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.action_back()

    @work(exit_on_error=False)
    async def _run_orchestrator(self) -> None:
        from ddev.ai.runtime.orchestrator import RUN_LOGGER
        from ddev.cli.meta.ai.tui.bridge import subscribe_to_run_events

        orchestrator: OrchestratorLike | None = None
        try:
            async with asyncio.TaskGroup() as notice_task_group:
                events = RunEvents(logger=RUN_LOGGER, notice_task_group=notice_task_group)
                subscribe_to_run_events(events, self.togo_app)
                if self._orchestrator_builder is not None:
                    orchestrator = self._orchestrator_builder(events)
                else:
                    orchestrator = self._build_real_orchestrator(events)
                self._orchestrator = orchestrator
                await orchestrator.run_async()
            # Let queued notices (including a possible timeout) update the screen first.
            self.call_later(self._mark_execution_completed)
        except asyncio.CancelledError:
            if self.togo_app.bridge_target is self:
                self.togo_app.execution_status = ExecutionStatus.IDLE
            raise
        except Exception as error:
            # The task group wraps the run failure after cancelling notice handlers.
            if isinstance(error, ExceptionGroup) and len(error.exceptions) == 1:
                error = error.exceptions[0]
            if isinstance(error, CredentialRefreshError) or orchestrator is None or orchestrator.failed_phase is None:
                self.post_message(ExecutionFailed(error))
        finally:
            if self.togo_app.bridge_target is self:
                self.togo_app.gateway_login_pending = False

    def _mark_execution_completed(self) -> None:
        if self.togo_app.bridge_target is self and self.togo_app.execution_status.is_active:
            self.togo_app.execution_status = ExecutionStatus.COMPLETED

    def _build_real_orchestrator(self, events: RunEvents) -> PhaseOrchestrator:
        """Construct the real PhaseOrchestrator for production use."""
        from ddev.ai.runtime.orchestrator import PhaseOrchestrator
        from ddev.ai.runtime.run_paths import RunPaths
        from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy

        write_root = Path(self.togo_app.ddev_app.repo.path)
        run_root = ai_runs_dir(write_root)
        if not run_root.resolve().is_relative_to(write_root.resolve()):
            raise ValueError(f"Refusing to use AI run directory outside repository: {run_root}")
        run_dir = run_root / flow_slug(self.flow)
        if self.resume and not run_dir.resolve().is_relative_to(run_root.resolve()):
            raise ValueError(f"Refusing to resume from outside the AI run directory: {run_dir}")

        def prepare_run_directory() -> None:
            if not run_root.resolve().is_relative_to(write_root.resolve()):
                raise ValueError(f"Refusing to use AI run directory outside repository: {run_root}")
            if not self.resume:
                if run_dir.is_symlink():
                    run_dir.unlink()
                elif run_dir.exists():
                    shutil.rmtree(run_dir)
            run_dir.mkdir(parents=True, exist_ok=True)

        runtime_variables = self.runtime_variables or {}
        integration = runtime_variables.get("integration")
        if not isinstance(integration, str):
            raise ValueError(
                f"Flow {self.flow.name!r} must declare a required 'integration' input; got {integration!r}"
            )

        resume_config = self._resume_config
        if self.resume and resume_config is None:
            resume_config = self.togo_app.resolve_resume(self.flow.name, run_root)
        return PhaseOrchestrator(
            resolved_flow=self.flow,
            phase_registry=self.togo_app.phase_registry,
            run_paths=RunPaths(run_dir),
            runtime_variables=runtime_variables,
            provider_registry=self.togo_app.provider_registry,
            file_access_policy=FileAccessPolicy(write_root=write_root, integration_name=integration),
            events=events,
            resume=resume_config,
            prepare_run_directory=prepare_run_directory,
        )

    def _show_startup_diagnostic(self, text: str) -> None:
        widget = self.query_one("#execution-startup-diagnostic", Static)
        widget.update(text)
        widget.display = True

    # ── Display helpers ──────────────────────────────────────────────────

    def _update_display(self) -> None:
        try:
            self.query_one("#pipeline", PipelineGraph).update_statuses(self._phase_statuses)
        except NoMatches:
            pass

    def _compact_error_detail(self, error: BaseException, phase_id: str | None = None) -> str:
        detail = next((line.strip() for line in str(error).splitlines() if line.strip()), type(error).__name__)
        if phase_id is not None:
            detail = detail.removeprefix(f"Phase '{phase_id}' failed: ")
            detail = detail.removeprefix(f"Phase '{phase_id}': ")
        if len(detail) > BANNER_ERROR_MAX_CHARS:
            detail = f"{detail[: BANNER_ERROR_MAX_CHARS - 1].rstrip()}…"
        return detail

    def _show_error_banner(self, message: str) -> None:
        try:
            widget = self.query_one("#execution-error", Static)
        except NoMatches:
            return
        widget.update(message)
        widget.display = True

    def _show_run_error(self, error: BaseException, phase_id: str | None = None) -> None:
        detail = self._compact_error_detail(error, phase_id)
        title = f"Run failed in {phase_id}" if phase_id is not None else "Run failed"
        hint = f"Select {phase_id} to view the full error." if phase_id is not None else ""
        message = f"{title}: {detail}"
        if hint:
            message = f"{message}\n{hint}"
        self._show_error_banner(message)

    def _show_phase_error_summary(self) -> None:
        ordered_errors = [
            (phase_id, self._phase_errors[phase_id])
            for phase_id in self._phase_statuses
            if phase_id in self._phase_errors
        ]
        if len(ordered_errors) == 1:
            phase_id, error = ordered_errors[0]
            self._show_run_error(error, phase_id)
            return

        lines = [f"Run failed — {len(ordered_errors)} phases failed"]
        lines.extend(f"{phase_id}: {self._compact_error_detail(error, phase_id)}" for phase_id, error in ordered_errors)
        lines.append("Select a failed phase to view its full error.")
        self._show_error_banner("\n".join(lines))

    def _mark_phase_failed(self, phase_id: str) -> None:
        self._phase_statuses[phase_id] = RunStatus.FAILED
        for (task_phase, task_name), status in list(self._task_statuses.items()):
            if task_phase == phase_id and status in (RunStatus.RUNNING, RunStatus.PENDING):
                self._task_statuses[(task_phase, task_name)] = RunStatus.FAILED

    def register_phase_log_screen(self, screen: PhaseLogScreen) -> None:
        self._open_phase_log_screens.setdefault(screen.phase_id, []).append(screen)
        for key, activity in self._active_activities.get(screen.phase_id, {}).items():
            screen.start_activity(key, activity)

    def unregister_phase_log_screen(self, screen: PhaseLogScreen) -> None:
        screens = self._open_phase_log_screens.get(screen.phase_id, [])
        if screen in screens:
            screens.remove(screen)

    def _write_output(self, renderable: PhaseLogEntry, phase_id: str | None = None) -> None:
        """Write a renderable to phase logs and record it for tests."""
        self._output_renders.append(renderable)
        self._output_write_count += 1
        if phase_id is not None:
            self._phase_logs.setdefault(phase_id, []).append(renderable)
            for screen in list(self._open_phase_log_screens.get(phase_id, [])):
                screen.write(renderable)

    def _activity_key(self, owner_id: str, role: str, iteration: int) -> str:
        return f"{owner_id}:{role}:{iteration}"

    def _tool_activity_key(self, owner_id: str, role: str, iteration: int) -> str:
        return f"{self._activity_key(owner_id, role, iteration)}:tools"

    def _start_activity(self, phase_id: str | None, key: str, activity: Activity) -> None:
        if phase_id is None:
            return
        self._active_activities.setdefault(phase_id, {})[key] = activity
        for screen in list(self._open_phase_log_screens.get(phase_id, [])):
            screen.start_activity(key, activity)

    def _stop_activity(self, phase_id: str | None, key: str) -> None:
        if phase_id is None:
            return
        self._active_activities.setdefault(phase_id, {}).pop(key, None)
        for screen in list(self._open_phase_log_screens.get(phase_id, [])):
            screen.stop_activity(key)

    def _stop_agent_activities(self, phase_id: str | None, owner_id: str, role: str) -> None:
        if phase_id is None:
            return
        prefix = f"{owner_id}:{role}:"
        for key in list(self._active_activities.setdefault(phase_id, {})):
            if key.startswith(prefix):
                self._stop_activity(phase_id, key)

    def _stop_phase_activities(self, phase_id: str) -> None:
        for key in list(self._active_activities.setdefault(phase_id, {})):
            self._stop_activity(phase_id, key)

    def on_notice_message(self, message: NoticeMessage) -> None:
        match message.notice:
            case PhaseStarted() as notice:
                self._on_phase_started(notice)
            case PhaseFinished() as notice:
                self._on_phase_finished(notice)
            case PhaseErrored() as notice:
                self._on_phase_errored(notice)
            case RunErrored():
                self._on_run_errored()
            case GatewayLoginPending(pending):
                self.togo_app.gateway_login_pending = pending
                if pending:
                    self._login_interrupted = False
            case GatewayLoginInterrupted():
                self._login_interrupted = True
            case RouteSelected(route) if route.fallback_reason:
                self._show_startup_diagnostic(
                    f"Using direct access. {route.fallback_reason} AI Gateway model availability was not checked."
                )
            case GatewayPreflightFinished(warning=warning) as result if warning is not None:
                self._show_startup_diagnostic(result.describe())
            case ModelsSelected(saved_models):
                self.notify(f"Loaded saved model selection: {', '.join(saved_models)}", timeout=4, markup=False)
            case ModelSelectionWarning(text):
                self.notify(text, severity="warning", timeout=4, markup=False)
            case RunTimedOut(error):
                self.togo_app.execution_status = ExecutionStatus.FAILED
                detail = f"{error}\n\n{LOGIN_INTERRUPTED_NOTE}" if self._login_interrupted else str(error)
                self._show_error_banner(detail)
            case AgentStarted() as notice:
                self._on_agent_started(notice)
            case AgentBeforeSend() as notice:
                self._on_agent_before_send(notice)
            case AgentResponded() as notice:
                self._on_agent_responded(notice)
            case ToolCalled() as notice:
                self._on_tool_called(notice)
            case BeforeCompact() as notice:
                self._on_before_compact(notice)
            case ContextCleared() as notice:
                self._on_context_cleared(notice)
            case AgentFinished() as notice:
                self._on_agent_finished(notice)
            case AgentErrored() as notice:
                self._on_agent_errored(notice)
            case BeforeGoalCheck() as notice:
                self._on_before_goal_check(notice)
            case AfterGoalCheck() as notice:
                self._on_after_goal_check(notice)

    def _on_phase_started(self, notice: PhaseStarted) -> None:
        self._phase_statuses[notice.phase_id] = RunStatus.RUNNING
        self._update_display()

    def _on_phase_finished(self, notice: PhaseFinished) -> None:
        self._phase_statuses[notice.phase_id] = RunStatus.DONE
        for (p, t), status in list(self._task_statuses.items()):
            if p == notice.phase_id and status in (RunStatus.RUNNING, RunStatus.PENDING):
                self._task_statuses[(p, t)] = RunStatus.DONE
        self._update_display()
        self._transition_to_finishing_if_phases_done()

    def _transition_to_finishing_if_phases_done(self) -> None:
        if self.togo_app.execution_status is ExecutionStatus.RUNNING and all(
            status is RunStatus.DONE for status in self._phase_statuses.values()
        ):
            self.togo_app.execution_status = ExecutionStatus.FINISHING

    def _on_phase_errored(self, notice: PhaseErrored) -> None:
        self._phase_errors[notice.phase_id] = notice.error
        self._stop_phase_activities(notice.phase_id)
        self._write_output(render_phase_error_line(notice.phase_id, notice.error), phase_id=notice.phase_id)
        if notice.phase_id in self._phase_statuses:
            self._mark_phase_failed(notice.phase_id)
        self._show_phase_error_summary()
        self._update_display()

    def _on_run_errored(self) -> None:
        self.togo_app.execution_status = ExecutionStatus.FAILED
        if self._phase_errors:
            self._show_phase_error_summary()
        else:
            self._show_error_banner("Run failed.")

    def on_execution_failed(self, msg: ExecutionFailed) -> None:
        self.togo_app.execution_status = ExecutionStatus.FAILED
        if isinstance(msg.error, SavedSelectionError):
            self._show_error_banner(str(msg.error))
            return
        if isinstance(msg.error, CredentialRefreshError):
            if msg.error.login_cancelled:
                self._show_error_banner(str(msg.error))
                return
            self.app.push_screen(CredentialRefreshModal(msg.error))
            if self._phase_errors:
                return
        self._show_run_error(msg.error)

    def on_phase_selected(self, msg: PhaseSelected) -> None:
        status = self._phase_statuses.get(msg.phase_id, RunStatus.PENDING)
        if status is RunStatus.FAILED and (error := self._phase_errors.get(msg.phase_id)) is not None:
            self.app.push_screen(PhaseErrorModal(msg.phase_id, error))
        elif status.has_started:
            self.app.push_screen(PhaseLogScreen(self.flow, msg.phase_id, self._phase_logs[msg.phase_id], source=self))
        else:
            self.app.push_screen(PhaseConfigScreen(self.flow, msg.phase_id))

    def _on_agent_started(self, notice: AgentStarted) -> None:
        phase_id = notice.scope.phase_id
        self._write_output(render_agent_start_header(notice.scope), phase_id=phase_id)
        if notice.tools:
            self._write_output(render_agent_tools_line(notice.tools), phase_id=phase_id)

    def _on_agent_before_send(self, notice: AgentBeforeSend) -> None:
        phase_id = notice.scope.phase_id
        if notice.prompt != TOOL_RESULTS_SENTINEL:
            self._write_output(render_prompt_panel(notice.scope, notice.prompt, "run artifacts"), phase_id=phase_id)
        key = self._activity_key(notice.scope.owner_id, notice.scope.role.value, notice.iteration)
        self._start_activity(phase_id, key, Activity(f"thinking · {notice.scope.owner_id} · {notice.scope.role.value}"))

    def _on_agent_responded(self, notice: AgentResponded) -> None:
        phase_id = notice.scope.phase_id
        key = self._activity_key(notice.scope.owner_id, notice.scope.role.value, notice.iteration)
        self._stop_activity(phase_id, key)
        self._write_output(render_response_header(notice.scope), phase_id=phase_id)
        if notice.response.text.strip():
            self._write_output(render_response_text(notice.response.text), phase_id=phase_id)
        for tool_call in notice.response.tool_calls:
            self._write_output(render_tool_call_line(tool_call), phase_id=phase_id)
        for search in notice.response.web_activity.searches:
            self._write_output(render_web_search_line(search), phase_id=phase_id)
        for fetch in notice.response.web_activity.fetches:
            self._write_output(render_web_fetch_line(fetch), phase_id=phase_id)
        if notice.response.tool_calls:
            tool_key = self._tool_activity_key(notice.scope.owner_id, notice.scope.role.value, notice.iteration)
            self._start_activity(phase_id, tool_key, Activity(_tool_activity_text(notice.response.tool_calls)))

    def _on_tool_called(self, notice: ToolCalled) -> None:
        # The loop emits results only after the whole batch has finished.
        tool_key = self._tool_activity_key(notice.scope.owner_id, notice.scope.role.value, notice.iteration)
        self._stop_activity(notice.scope.phase_id, tool_key)
        self._write_output(render_tool_result_line(notice.tool_call, notice.result), phase_id=notice.scope.phase_id)

    def _on_before_compact(self, notice: BeforeCompact) -> None:
        self._write_output(render_compact_notice(), phase_id=notice.scope.phase_id)

    def _on_context_cleared(self, notice: ContextCleared) -> None:
        self._write_output(render_context_cleared_notice(), phase_id=notice.scope.phase_id)

    def _on_agent_finished(self, notice: AgentFinished) -> None:
        phase_id = notice.scope.phase_id
        self._stop_agent_activities(phase_id, notice.scope.owner_id, notice.scope.role.value)
        self._write_output(render_agent_finish_line(notice.scope, notice.result), phase_id=phase_id)

    def _on_agent_errored(self, notice: AgentErrored) -> None:
        phase_id = notice.scope.phase_id
        self._stop_agent_activities(phase_id, notice.scope.owner_id, notice.scope.role.value)
        self._write_output(render_agent_error_line(notice.scope, notice.error), phase_id=phase_id)
        if phase_id is not None:
            self._mark_phase_failed(phase_id)
        self._update_display()

    def _on_before_goal_check(self, notice: BeforeGoalCheck) -> None:
        key = (notice.phase_id, notice.task_name)
        if key in self._task_statuses:
            self._task_statuses[key] = RunStatus.RUNNING
            self._update_display()

    def _on_after_goal_check(self, notice: AfterGoalCheck) -> None:
        key = (notice.phase_id, notice.task_name)
        if key in self._task_statuses:
            self._task_statuses[key] = RunStatus.DONE if notice.valid else RunStatus.FAILED
            self._update_display()
