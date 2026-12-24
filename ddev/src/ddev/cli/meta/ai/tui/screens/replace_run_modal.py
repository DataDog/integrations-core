# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""ReplaceRunModal — requires deliberate confirmation before replacing saved run state."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Static

from ddev.cli.meta.ai.launch import RunTargetInspection, RunTargetState

STATE_LABELS = {
    RunTargetState.PARTIAL: "an incomplete",
    RunTargetState.COMPLETED: "a completed",
    RunTargetState.UNRECOGNIZED: "an unrecognized nonempty",
}


class ReplaceRunModal(ModalScreen[bool]):
    """Confirm whether to replace existing run state for a flow."""

    AUTO_FOCUS = "#btn-keep-existing"
    BINDINGS = [Binding("escape", "keep_existing", "Keep existing")]

    def __init__(self, inspection: RunTargetInspection) -> None:
        super().__init__()
        self.inspection = inspection

    def compose(self) -> ComposeResult:
        state_label = STATE_LABELS.get(self.inspection.state, "an existing")
        dialog = Widget(id="dialog", classes="replace-run")
        dialog.border_title = "Replace existing run"
        with dialog:
            yield Static(
                f"This checkout already contains {state_label} run directory:\n"
                f"{self.inspection.run_dir}\n\n"
                "Starting a fresh run will clear that directory once preflight succeeds. "
                "If preflight fails or is cancelled, the saved state stays intact.",
                markup=False,
            )
            with Horizontal(classes="modal-actions"):
                yield Button("Keep existing", id="btn-keep-existing", variant="primary")
                yield Button("Replace run", id="btn-replace-run", variant="error")

    def action_keep_existing(self) -> None:
        """Dismiss the confirmation without launching."""
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-keep-existing":
            self.dismiss(False)
        elif event.button.id == "btn-replace-run":
            self.dismiss(True)
