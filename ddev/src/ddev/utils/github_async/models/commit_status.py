# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from enum import StrEnum, auto

from pydantic import BaseModel, ConfigDict


class CommitStatusState(StrEnum):
    """The permitted states in a create-commit-status request."""

    ERROR = auto()
    FAILURE = auto()
    PENDING = auto()
    SUCCESS = auto()


class CommitStatus(BaseModel):
    """Fields shared by the create-status and combined-status responses.

    The response's `state` is a string, unlike the create request's enum.
    https://docs.github.com/en/rest/commits/statuses#create-a-commit-status
    """

    model_config = ConfigDict(extra="ignore")

    id: int
    state: str
    context: str
    description: str | None
    target_url: str | None


class CombinedCommitStatus(BaseModel):
    """Combined state and the latest status for each context on this page.

    The `simple-commit-status` entries share the fields modeled by `CommitStatus`.
    https://docs.github.com/en/rest/commits/statuses#get-the-combined-status-for-a-specific-reference
    """

    model_config = ConfigDict(extra="ignore")

    state: str
    sha: str
    total_count: int
    statuses: list[CommitStatus]
