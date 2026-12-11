# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto
from typing import TYPE_CHECKING

from ddev.ai.run_events import Notice, Question
from ddev.ai.runtime.errors import RefreshFailureCause

if TYPE_CHECKING:
    from ddev.ai.runtime.manifest import RunManifest, RunRoute


@dataclass(frozen=True)
class RouteSelected(Notice):
    """The run fixed its model route at startup."""

    route: RunRoute


@dataclass(frozen=True)
class ModelsSelected(Notice):
    manifest: RunManifest


class LegacyResumeAction(StrEnum):
    RESUME = auto()
    CANCEL = auto()


class ConfirmLegacyResume(Question[LegacyResumeAction]):
    """Ask before resolving models for a run without a saved selection."""


@dataclass(frozen=True)
class GatewayLoginPending(Notice):
    pending: bool


class GatewayLoginInterrupted(Notice):
    """The run cancelled an in-flight login or its recovery dialog."""


class LoginAction(StrEnum):
    RETRY = auto()
    CANCEL = auto()


@dataclass(frozen=True)
class GatewayLoginFailed(Question[LoginAction]):
    cause: RefreshFailureCause
    rejected: bool


class RunErrored(Notice):
    """A phase failure requested run shutdown."""


@dataclass(frozen=True)
class RunTimedOut(Notice):
    error: Exception
