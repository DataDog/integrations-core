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
    from ddev.ai.runtime.connections import RunRoute


@dataclass(frozen=True)
class RouteSelected(Notice):
    """The run fixed its model route at startup."""

    route: RunRoute


@dataclass(frozen=True)
class GatewayPreflightFinished(Notice):
    warning: str | None = None

    def describe(self) -> str:
        if self.warning is not None:
            return f"AI Gateway preflight could not check model availability. Continuing. {self.warning}"
        return "AI Gateway preflight: all selected models are advertised."


@dataclass(frozen=True)
class ModelsSelected(Notice):
    """Resume successfully loaded the saved models."""

    saved_models: tuple[str, ...]


@dataclass(frozen=True)
class ModelSelectionWarning(Notice):
    text: str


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
