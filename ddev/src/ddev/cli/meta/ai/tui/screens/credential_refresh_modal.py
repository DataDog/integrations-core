# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Static

from ddev.ai.runtime.errors import CredentialRefreshError, RefreshFailureCause
from ddev.ai.runtime.notices import GatewayLoginFailed, LoginAction

if TYPE_CHECKING:
    from ddev.cli.meta.ai.tui.app import TogoApp


LOGIN_PROBLEMS = {
    RefreshFailureCause.LOGIN_TIMED_OUT: (
        "dd-auth login timed out",
        "The dd-auth login was not completed in time. Retrying runs dd-auth again and may open a browser.",
    ),
    RefreshFailureCause.CALLBACK_PORTS_UNAVAILABLE: (
        "dd-auth callback ports are unavailable",
        "Another dd-auth login may be in progress. Finish or close it before retrying.",
    ),
}


async def respond_to_gateway_login(app: TogoApp, question: GatewayLoginFailed) -> LoginAction:
    modal = LoginRecoveryModal(question)
    answer: asyncio.Future[LoginAction] = asyncio.get_running_loop().create_future()

    def reply(action: LoginAction | None) -> None:
        if not answer.done():
            answer.set_result(LoginAction.CANCEL if action is None else action)

    app.push_screen(modal, reply)
    try:
        return await answer
    finally:
        if modal.is_current:
            modal.dismiss(LoginAction.CANCEL)


class LoginRecoveryModal(ModalScreen[LoginAction]):
    AUTO_FOCUS = "#btn-retry"
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(self, question: GatewayLoginFailed) -> None:
        super().__init__()
        if question.cause is RefreshFailureCause.NO_BROWSER:
            command = "dd-auth --no-cache -- true" if question.rejected else "dd-auth -- true"
            self._title = "dd-auth could not open a browser"
            self._instructions = (
                f"{question.cause} Run {command} in a terminal on this machine and follow its instructions: "
                "open the URL it prints in any browser, then run the curl command it describes with the localhost "
                "address that failed to load."
            )
        else:
            self._title, self._instructions = LOGIN_PROBLEMS[question.cause]

    def compose(self) -> ComposeResult:
        dialog = Widget(id="dialog", classes="phase-error")
        dialog.border_title = self._title
        with dialog:
            with VerticalScroll(id="phase-error-details"):
                yield Static(
                    f"{self._instructions}\n\nChoose Retry to try again or Cancel to stop the run.",
                    id="credential-refresh-message",
                    markup=False,
                )
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="btn-cancel")
                yield Button("Retry", id="btn-retry", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(LoginAction.RETRY if event.button.id == "btn-retry" else LoginAction.CANCEL)


class CredentialRefreshModal(ModalScreen[None]):
    AUTO_FOCUS = "#btn-close"
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, error: CredentialRefreshError) -> None:
        super().__init__()
        self._error = error

    def compose(self) -> ComposeResult:
        dialog = Widget(id="dialog", classes="phase-error")
        dialog.border_title = "AI Gateway login failed" if self._error.startup else "Credential refresh failed"
        with dialog:
            with VerticalScroll(id="phase-error-details"):
                yield Static(str(self._error), id="credential-refresh-message", markup=False)
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="btn-close", variant="primary")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-close":
            self.action_close()
