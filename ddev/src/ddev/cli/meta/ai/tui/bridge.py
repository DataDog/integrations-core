# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Connect run notices and questions to the Textual app."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from ddev.ai.run_events import Notice, RunEvents
from ddev.ai.runtime.notices import DdAuthMissing, GatewayLoginFailed
from ddev.cli.meta.ai.tui.messages import NoticeMessage
from ddev.cli.meta.ai.tui.screens.credential_refresh_modal import respond_to_gateway_login
from ddev.cli.meta.ai.tui.screens.dd_auth_modal import respond_to_dd_auth_missing

if TYPE_CHECKING:
    from ddev.cli.meta.ai.tui.app import TogoApp


def subscribe_to_run_events(events: RunEvents, app: TogoApp) -> None:
    async def forward(notice: Notice) -> None:
        app.bridge_target.post_message(NoticeMessage(notice))

    events.subscribe(Notice, forward, exact=False)
    events.respond(GatewayLoginFailed.answered_by(partial(respond_to_gateway_login, app)))
    events.respond(DdAuthMissing.answered_by(partial(respond_to_dd_auth_missing, app)))
