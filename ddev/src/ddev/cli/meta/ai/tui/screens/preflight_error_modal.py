# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Static


class PreflightErrorModal(ModalScreen[None]):
    """Show why a run could not start, over the execution view."""

    AUTO_FOCUS = "#btn-close"
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        dialog = Widget(id="dialog", classes="preflight-error")
        dialog.border_title = "The run could not start"
        with dialog:
            yield Static(self._message, id="preflight-error-message", markup=False)
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="btn-close", variant="primary")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-close":
            self.action_close()
