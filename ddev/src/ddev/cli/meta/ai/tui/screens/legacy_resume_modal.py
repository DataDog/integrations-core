# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Static

from ddev.ai.runtime.manifest import LEGACY_RESUME_WARNING
from ddev.ai.runtime.notices import ConfirmLegacyResume, LegacyResumeAction

if TYPE_CHECKING:
    from ddev.cli.meta.ai.tui.app import TogoApp


async def confirm_legacy_resume(app: TogoApp, _question: ConfirmLegacyResume) -> LegacyResumeAction:
    modal = LegacyResumeModal()
    try:
        return await app.push_screen_wait(modal) or LegacyResumeAction.CANCEL
    finally:
        if modal.is_current:
            modal.dismiss(LegacyResumeAction.CANCEL)


class LegacyResumeModal(ModalScreen[LegacyResumeAction]):
    AUTO_FOCUS = "#legacy-cancel"
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def compose(self) -> ComposeResult:
        dialog = Widget(id="dialog", classes="phase-error")
        dialog.border_title = "Resume without a recorded model selection?"
        with dialog:
            with VerticalScroll(id="phase-error-details"):
                yield Static(LEGACY_RESUME_WARNING, markup=False)
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="legacy-cancel")
                yield Button("Resume with current settings", id="legacy-resume", variant="warning")

    def action_cancel(self) -> None:
        self.dismiss(LegacyResumeAction.CANCEL)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "legacy-resume":
            self.dismiss(LegacyResumeAction.RESUME)
        else:
            self.action_cancel()
