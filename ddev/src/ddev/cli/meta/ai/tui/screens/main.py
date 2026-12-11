# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""MainScreen — lists valid and broken configuration-engine flow results."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import Static

from ddev.ai.runtime.manifest import SavedSelectionError
from ddev.cli.meta.ai.tui.runs import ai_runs_dir, has_resumable_run, read_run_manifest
from ddev.cli.meta.ai.tui.screens.base import TogoScreen
from ddev.cli.meta.ai.tui.widgets.flow_card import FlowCard


class MainScreen(TogoScreen):
    """Main dashboard screen listing all available flows."""

    AUTO_FOCUS = "FlowCard"
    TITLE = "Flows"

    @property
    def runs_dir(self) -> Path:
        return ai_runs_dir(self.togo_app.ddev_app.repo.path)

    def compose_body(self) -> Iterator[Widget]:
        results = sorted(self.togo_app.engine.flows.values(), key=lambda result: result.name.casefold())
        yield Static(f"DISCOVERED FLOWS · {len(results)}", classes="eyebrow")
        grid = VerticalScroll(id="flow-grid")
        for i, result in enumerate(results):
            resumable = result.resolved is not None and has_resumable_run(result.resolved, self.runs_dir)
            grid.compose_add_child(FlowCard(result=result, index=i, resumable=resumable))
        yield grid

    def on_flow_card_selected(self, event: FlowCard.Selected) -> None:
        if event.result.resolved is not None:
            from ddev.cli.meta.ai.tui.screens.flow import FlowScreen

            self.app.push_screen(FlowScreen(event.result.resolved, runs_dir=self.runs_dir))
            return
        from ddev.cli.meta.ai.tui.screens.diagnostics_modal import FlowDiagnosticsModal
        from ddev.cli.meta.ai.tui.screens.flow import FlowScreen

        try:
            manifest = read_run_manifest(self.runs_dir, event.result.name)
        except SavedSelectionError:
            manifest = None
        if manifest is not None:
            flow = self.togo_app.engine.resolve_for_resume(event.result.name, manifest)
            if flow is not None and has_resumable_run(flow, self.runs_dir):
                self.app.push_screen(FlowScreen(flow, runs_dir=self.runs_dir, launch_available=False))
                return
        self.app.push_screen(FlowDiagnosticsModal(event.result))
