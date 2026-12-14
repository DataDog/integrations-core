# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
import math
import time
from dataclasses import dataclass, field
from typing import Literal

from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import Answered, NotAnswered, RunEvents, Unanswered
from ddev.ai.runtime.errors import CredentialRefreshError, RefreshFailureCause
from ddev.ai.runtime.notices import GatewayLoginFailed, GatewayLoginInterrupted, GatewayLoginPending, LoginAction
from ddev.utils import dd_auth

# Allow for up to 8 hours of reuse on a 24-hour PAT, with an hour of margin.
TOKEN_USE_WINDOW = 15 * 60 * 60
LOGIN_HELP = "Run dd-auth -- /usr/bin/true in a terminal, then retry."
REPLACE_PAT_HELP = "Run dd-auth --no-cache -- /usr/bin/true in a terminal, then retry."
DD_AUTH_INSTALL_HELP = "Install dd-auth or run ddev config set ai.use_ai_gateway false."
STARTUP_RETRY_HELP = "Retry the same command or, in Togo, choose the same action as before (Launch or Resume)."
RESUME_RUN_HELP = (
    "Open ddev meta ai, select the flow, then choose Resume. Completed phases are kept. "
    "The interrupted phase starts again from its first task and may redo work."
)
LOGIN_INTERRUPTED_MESSAGE = "The run was waiting for the dd-auth login."
LOGIN_INTERRUPTED_NOTE = f"{LOGIN_INTERRUPTED_MESSAGE} {RESUME_RUN_HELP}"
INTERACTIVE_FAILURES = frozenset(
    {
        RefreshFailureCause.NO_BROWSER,
        RefreshFailureCause.LOGIN_TIMED_OUT,
        RefreshFailureCause.CALLBACK_PORTS_UNAVAILABLE,
    }
)


class GatewayAuthError(RunAbortError):
    """A safe-to-display Gateway authentication failure."""


def gateway_refresh_error(
    cause: RefreshFailureCause,
    *,
    startup: bool = False,
    login_cancelled: bool = False,
    login_unanswered: Unanswered | None = None,
    rejected: bool = False,
) -> CredentialRefreshError:
    if cause is RefreshFailureCause.NO_BROWSER:
        login_help = _no_browser_instructions(rejected)
    elif cause is RefreshFailureCause.LAUNCH_FAILED:
        login_help = DD_AUTH_INSTALL_HELP
    elif cause is RefreshFailureCause.PAT_MISSING:
        login_help = dd_auth.UPGRADE_HELP
    else:
        login_help = (
            f"Run {_manual_login_command(rejected)} in a terminal to log in again. It opens a browser, or on a machine "
            "without one it prints a URL and curl instructions for the redirect."
        )
    return CredentialRefreshError(
        Route.AI_GATEWAY,
        cause,
        "The run could not start on the AI Gateway without a usable credential."
        if startup
        else "This run uses the AI Gateway. Its token expired or was rejected and could not be refreshed.",
        (f"1. {login_help}", f"2. {STARTUP_RETRY_HELP if startup else RESUME_RUN_HELP}"),
        startup=startup,
        login_cancelled=login_cancelled,
        login_unanswered=login_unanswered,
    )


@dataclass(frozen=True)
class GatewayToken:
    """An in-memory PAT with a local use cutoff, not the issuer's expiry time."""

    value: str = field(repr=False)
    use_until: float


@dataclass(frozen=True)
class GatewayRefreshFailure:
    cause: RefreshFailureCause
    rejected: bool
    outcome: Literal[LoginAction.CANCEL] | Unanswered | None = None

    def to_error(self, *, startup: bool) -> CredentialRefreshError:
        return gateway_refresh_error(
            self.cause,
            startup=startup,
            login_cancelled=self.outcome is LoginAction.CANCEL,
            login_unanswered=self.outcome if isinstance(self.outcome, Unanswered) else None,
            rejected=self.rejected,
        )


class GatewayTokenProducer:
    """Share one Gateway PAT across providers and refresh it on demand."""

    def __init__(self, events: RunEvents) -> None:
        self._events = events
        self._executable = dd_auth.find_dd_auth()
        # A rejection applies to the shared PAT, not to one provider's request.
        self._token: GatewayToken | None = None
        self._rejected = False
        # The lock covers acquisition and Retry/Cancel so waiters can reuse the outcome.
        self._refresh_lock = asyncio.Lock()
        # With no new PAT, waiters fail instead of reopening login during shutdown.
        self._refresh_failure: GatewayRefreshFailure | None = None
        self._closed = False

    @property
    def available(self) -> bool:
        return self._executable is not None

    async def token_for(self, provider: str, *, startup: bool = False) -> str:
        async with self._refresh_lock:
            self._ensure_open()
            if self._refresh_failure is not None:
                raise self._refresh_failure.to_error(startup=startup)
            previous = self._token
            if previous is not None and not self._rejected and time.time() < previous.use_until:
                return previous.value
            if self._executable is None:
                raise GatewayAuthError(DD_AUTH_INSTALL_HELP)

            rejected_pat = previous.value if previous is not None and self._rejected else None
            try:
                result = await self._acquire(self._executable, rejected_pat)
            except asyncio.CancelledError as error:
                if startup:
                    error.add_note(f"{LOGIN_INTERRUPTED_MESSAGE} {STARTUP_RETRY_HELP}")
                else:
                    await self._events.notify(GatewayLoginInterrupted())
                raise

            self._ensure_open()
            if isinstance(result, GatewayToken) and previous is not None and result.value == previous.value:
                result = GatewayRefreshFailure(RefreshFailureCause.CREDENTIAL_UNCHANGED, rejected=self._rejected)
            if isinstance(result, GatewayRefreshFailure):
                self._refresh_failure = result
                raise result.to_error(startup=startup)
            self._token = result
            self._rejected = False
            return result.value

    async def _acquire(self, executable: str, rejected_pat: str | None) -> GatewayToken | GatewayRefreshFailure:
        rejected = rejected_pat is not None
        while True:
            self._ensure_open()
            started = time.time()
            try:
                token = await self._acquire_with_progress(executable, rejected_pat)
            except dd_auth.DdAuthError as error:
                self._ensure_open()
                cause = _login_failure(error)
                if cause in INTERACTIVE_FAILURES:
                    # Run cancellation closes the dialog; don't impose a second deadline on the user.
                    match await self._events.ask(GatewayLoginFailed(cause, rejected), timeout=math.inf):
                        case Answered(LoginAction.RETRY):
                            continue
                        case Answered(LoginAction.CANCEL):
                            return GatewayRefreshFailure(cause, rejected, LoginAction.CANCEL)
                        case NotAnswered(reason):
                            return GatewayRefreshFailure(cause, rejected, reason)
                return GatewayRefreshFailure(cause, rejected)
            return GatewayToken(token, started + TOKEN_USE_WINDOW)

    async def _acquire_with_progress(self, executable: str, rejected_pat: str | None) -> str:
        pending = False

        async def login_pending(_: dd_auth.DdAuthLoginPending) -> None:
            nonlocal pending
            if not pending:
                pending = True
                await self._events.notify(GatewayLoginPending(True))

        try:
            return await dd_auth.acquire_datadog_pat(executable, rejected_pat=rejected_pat, on_progress=login_pending)
        finally:
            if pending:
                await self._events.notify(GatewayLoginPending(False))

    def token_for_probe(self) -> str:
        """Return the pre-acquired credential without starting login inside the probe deadline."""
        self._ensure_open()
        if self._token is None or self._rejected:
            raise GatewayAuthError("AI Gateway startup probe requires a pre-acquired credential.")
        return self._token.value

    def reject(self, token: str) -> None:
        if self._token is not None and self._token.value == token:
            self._rejected = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise GatewayAuthError(f"AI Gateway credential is not available. {LOGIN_HELP}")

    def clear(self) -> None:
        self._closed = True
        self._token = None
        self._refresh_failure = None


def _manual_login_command(rejected: bool) -> str:
    return "dd-auth --no-cache -- true" if rejected else "dd-auth -- true"


def _no_browser_instructions(rejected: bool) -> str:
    command = _manual_login_command(rejected)
    return (
        f"Run {command} in a terminal on this machine and follow its instructions: open the URL it prints in any "
        "browser, then run the curl command it describes with the localhost address that failed to load."
    )


def _login_failure(error: dd_auth.DdAuthError) -> RefreshFailureCause:
    if isinstance(error, dd_auth.DdAuthLaunchError):
        return RefreshFailureCause.LAUNCH_FAILED
    if isinstance(error, dd_auth.DdAuthTimeoutError):
        return RefreshFailureCause.LOGIN_TIMED_OUT
    if isinstance(error, dd_auth.DdAuthNoBrowserError):
        return RefreshFailureCause.NO_BROWSER
    if isinstance(error, dd_auth.DdAuthCallbackPortsError):
        return RefreshFailureCause.CALLBACK_PORTS_UNAVAILABLE
    if isinstance(error, dd_auth.DdAuthMissingPatError):
        return RefreshFailureCause.PAT_MISSING
    if isinstance(error, dd_auth.DdAuthLoginError):
        return RefreshFailureCause.LOGIN_FAILED
    return RefreshFailureCause.ACQUISITION_FAILED
