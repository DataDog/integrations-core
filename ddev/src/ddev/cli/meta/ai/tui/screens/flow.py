# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""FlowScreen — flow overview, pipeline preview, and launch/resume actions."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from textual import work
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import Button, Static

from ddev.ai.config.models import AgentConfig, FlowResult, ResolvedFlow
from ddev.cli.meta.ai.launch import (
    LaunchIntent,
    LaunchRefusedError,
    inspect_run_target_async,
)
from ddev.cli.meta.ai.runs import ai_runs_dir, flow_resume_state
from ddev.cli.meta.ai.tui.screens.base import TogoScreen
from ddev.cli.meta.ai.tui.screens.launch_modal import LaunchInputValues
from ddev.cli.meta.ai.tui.screens.phase_config import PhaseConfigScreen
from ddev.cli.meta.ai.tui.status import RunStatus
from ddev.cli.meta.ai.tui.widgets.pipeline_graph import PhaseSelected, PipelineGraph

if TYPE_CHECKING:
    from ddev.ai.config.engine import ResumeConfiguration


class FlowScreen(TogoScreen):
    """Show resolved flow details and controls for launching or resuming execution."""

    AUTO_FOCUS = "#launch-btn"
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("l", "launch", "Launch"),
    ]

    def __init__(
        self,
        flow: ResolvedFlow,
        runs_dir: Path | None = None,
        *,
        broken_result: FlowResult | None = None,
        resume_config: ResumeConfiguration | None = None,
    ) -> None:
        super().__init__()
        self.flow = flow
        self._runs_dir = runs_dir
        self._broken_result = broken_result
        self._resume_config = resume_config
        self._togo_title = flow.name or "Flow"

    def compose_body(self) -> Iterator[Widget]:
        with Horizontal(id="flow-body"):
            yield from self._compose_overview()

            graph = PipelineGraph(
                self.flow,
                {entry.phase: RunStatus.PENDING for entry in self.flow.flow},
                id="flow-pipeline",
            )
            graph.border_title = "Pipeline"
            yield graph

        with Horizontal(id="actions"):
            yield Button("Back", id="back")
            yield Button("Launch ▶", id="launch-btn", variant="primary", disabled=self._broken_result is not None)
            if self._broken_result is not None:
                yield Button("Diagnostics", id="diagnostics")
            resume_btn = Button("Resume", id="resume", variant="warning")
            resume_btn.display = False
            yield resume_btn

    def _compose_overview(self) -> Iterator[Widget]:
        overview = VerticalScroll(id="flow-overview", classes="panel")
        overview.border_title = "overview"
        with overview:
            if self.flow.description:
                yield Static(self.flow.description, id="flow-description", classes="desc")
            if self._broken_result is not None:
                yield Static("Fix the current flow configuration before launching a new run.", markup=False)

            if self.flow.agents:
                yield Static("AGENTS", classes="eyebrow")
                with Vertical(id="flow-agents"):
                    for name, config in self.flow.agents.items():
                        yield from self._compose_agent_summary(name, config)

            if self.flow.inputs:
                yield Static("INPUTS", classes="eyebrow")
                with Vertical(id="flow-inputs"):
                    for flow_input in self.flow.inputs:
                        marker = "required" if flow_input.required else "optional"
                        yield Static(f"○ {flow_input.label} · {marker}", classes="flow-input-row")

    def _compose_agent_summary(self, name: str, config: AgentConfig) -> Iterator[Widget]:
        row = Vertical(classes="flow-agent-row")
        with row:
            yield Static(f"◆ {name} · {config.model}", classes="flow-agent-heading")
            if config.tools:
                yield Static(" · ".join(config.tools), classes="flow-agent-tools")

    def on_screen_resume(self) -> None:
        runs_dir = self._runs_dir or ai_runs_dir(self.togo_app.ddev_app.repo.path)
        resumable, completed = flow_resume_state(self.flow, runs_dir)
        self.query_one("#resume", Button).display = resumable
        graph = self.query_one("#flow-pipeline", PipelineGraph)
        graph.update_statuses(dict.fromkeys(completed, RunStatus.CHECKPOINTED))

    def on_phase_selected(self, event: PhaseSelected) -> None:
        self.app.push_screen(PhaseConfigScreen(self.flow, event.phase_id))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "back":
                self.app.pop_screen()
            case "launch-btn":
                self.action_launch()
            case "resume":
                self._do_resume()
            case "diagnostics" if self._broken_result is not None:
                from ddev.cli.meta.ai.tui.screens.diagnostics_modal import FlowDiagnosticsModal

                self.app.push_screen(FlowDiagnosticsModal(self._broken_result))

    def on_unmount(self) -> None:
        self.workers.cancel_group(self, "launch-inspect")

    def action_launch(self) -> None:
        if self._broken_result is not None:
            return
        self._inspect_and_launch()

    @work(exclusive=True, group="launch-inspect")
    async def _inspect_and_launch(self) -> None:
        from ddev.cli.meta.ai.tui.screens.execution import ExecutionScreen
        from ddev.cli.meta.ai.tui.screens.launch_modal import LaunchModal
        from ddev.cli.meta.ai.tui.screens.replace_run_modal import ReplaceRunModal

        try:
            snapshot = await inspect_run_target_async(self.flow, repo_root=self.togo_app.ddev_app.repo.path)
        except LaunchRefusedError as error:
            if self.is_mounted and self.app.screen is self:
                self.notify(str(error), severity="error", markup=False)
            return

        if not self.is_mounted or self.app.screen is not self:
            return

        def _open_launch_modal(intent: LaunchIntent) -> None:
            if not self.is_mounted or self.app.screen is not self:
                return

            def _on_dismiss(values: LaunchInputValues | None) -> None:
                if values is not None and self.is_mounted:
                    self.app.push_screen(
                        ExecutionScreen(
                            self.flow,
                            runtime_variables=values,
                            runs_dir=self._runs_dir,
                            launch_intent=intent,
                        )
                    )

            self.app.push_screen(LaunchModal(self.flow), _on_dismiss)

        if snapshot.is_occupied:

            def _on_replace_confirmed(confirmed: bool) -> None:
                if confirmed:
                    _open_launch_modal(LaunchIntent.replace(snapshot))

            self.app.push_screen(ReplaceRunModal(snapshot), _on_replace_confirmed)
            return

        _open_launch_modal(LaunchIntent.fresh_only())

    def _do_resume(self) -> None:
        from ddev.cli.meta.ai.tui.screens.execution import ExecutionScreen
        from ddev.cli.meta.ai.tui.screens.launch_modal import LaunchModal

        def _on_dismiss(values: LaunchInputValues | None) -> None:
            if values is not None:
                self.app.push_screen(
                    ExecutionScreen(
                        self.flow,
                        runtime_variables=values,
                        resume=True,
                        runs_dir=self._runs_dir,
                        resume_config=self._resume_config,
                    )
                )

        self.app.push_screen(LaunchModal(self.flow), _on_dismiss)
