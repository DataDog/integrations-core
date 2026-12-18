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

from ddev.ai.config.errors import ConfigError
from ddev.ai.runtime.model_selection import MODEL_SELECTION_NAME, SavedSelectionError
from ddev.cli.meta.ai.tui.runs import ai_runs_dir, has_resumable_run, resume_directory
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
            grid.compose_add_child(FlowCard(result=result, index=i))
        yield grid

    def on_screen_resume(self) -> None:
        runs_dir = self.runs_dir
        for card in self.query(FlowCard):
            if card.flow is not None:
                card.resumable = has_resumable_run(card.flow, runs_dir)

    def on_flow_card_selected(self, event: FlowCard.Selected) -> None:
        if event.result.resolved is not None:
            from ddev.cli.meta.ai.tui.screens.flow import FlowScreen

            self.app.push_screen(FlowScreen(event.result.resolved, runs_dir=self.runs_dir))
            return
        from ddev.cli.meta.ai.tui.screens.diagnostics_modal import FlowDiagnosticsModal
        from ddev.cli.meta.ai.tui.screens.flow import FlowScreen

        try:
            run_dir = resume_directory(self.runs_dir, event.result.name)
            resume = (
                self.togo_app.resolve_resume(event.result.name, self.runs_dir)
                if (run_dir / MODEL_SELECTION_NAME).is_file()
                else None
            )
        except (ConfigError, SavedSelectionError):
            pass
        else:
            if resume is not None and has_resumable_run(resume.flow, self.runs_dir):
                self.app.push_screen(
                    FlowScreen(resume.flow, runs_dir=self.runs_dir, broken_result=event.result, resume_config=resume)
                )
                return
        self.app.push_screen(FlowDiagnosticsModal(event.result))
