# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from textual.widgets import Static

LOGIN_PENDING = "Waiting for the dd-auth login. A browser window may have opened; complete the login there."


class LoginPendingNotice(Static):
    def __init__(self) -> None:
        super().__init__(LOGIN_PENDING, id="gateway-login-notice", markup=False)
        self.display = False

    def on_mount(self) -> None:
        self.watch(self.app, "gateway_login_pending", self._set_pending)

    def _set_pending(self, pending: bool) -> None:
        self.display = pending
