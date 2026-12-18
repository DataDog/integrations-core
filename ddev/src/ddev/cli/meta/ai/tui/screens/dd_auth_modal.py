# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Static

from ddev.ai.runtime.notices import DdAuthAction, DdAuthMissing

if TYPE_CHECKING:
    from ddev.cli.meta.ai.tui.app import TogoApp


API_KEYS_BILLED = (
    "You can also run this flow with your API keys. Its requests are then billed to those keys' accounts. "
    "This run keeps using your API keys every time it continues, including if you resume it later."
)
API_KEYS_UNAVAILABLE = "There's no API key fallback for this run: {reason}"


async def respond_to_dd_auth_missing(app: TogoApp, question: DdAuthMissing) -> DdAuthAction:
    modal = DdAuthMissingModal(question)
    answer: asyncio.Future[DdAuthAction] = asyncio.get_running_loop().create_future()

    def reply(action: DdAuthAction | None) -> None:
        if not answer.done():
            answer.set_result(DdAuthAction.CANCEL if action is None else action)

    app.push_screen(modal, reply)
    try:
        return await answer
    finally:
        if modal.is_current:
            modal.dismiss(DdAuthAction.CANCEL)


class DdAuthMissingModal(ModalScreen[DdAuthAction]):
    """Ask what to run on when AI Gateway's executable is not installed."""

    AUTO_FOCUS = "#btn-retry"
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(self, question: DdAuthMissing) -> None:
        super().__init__()
        self._fallback_unavailable = question.fallback_unavailable

    def compose(self) -> ComposeResult:
        dialog = Widget(id="dialog", classes="dd-auth")
        dialog.border_title = "dd-auth is not installed"
        if self._fallback_unavailable is None:
            fallback = API_KEYS_BILLED
        else:
            fallback = API_KEYS_UNAVAILABLE.format(reason=self._fallback_unavailable)
        with dialog:
            yield Static(
                "ddev is configured to authenticate through AI Gateway, which needs dd-auth, but dd-auth isn't "
                "installed on this computer.\n"
                "Install dd-auth, then choose Retry. If Retry still can't find it, close Togo and open it again.\n"
                f"{fallback}",
                id="dd-auth-missing-message",
                markup=False,
            )
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="btn-cancel")
                yield Button("Retry", id="btn-retry", variant="primary")
                if self._fallback_unavailable is None:
                    yield Button("Use my API key", id="btn-use-api-key")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        actions = {
            "btn-retry": DdAuthAction.RETRY,
            "btn-use-api-key": DdAuthAction.USE_API_KEY,
        }
        self.dismiss(actions.get(event.button.id, DdAuthAction.CANCEL))
