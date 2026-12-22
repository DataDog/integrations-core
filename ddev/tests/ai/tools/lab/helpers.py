# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from collections.abc import Sequence

from ddev.ai.tools.lab.lab import LabCommandResult, LabError


class FakeLab:
    """A lab that returns a preset result, or raises a preset error, and records each command."""

    def __init__(self, result: LabCommandResult | None = None, error: LabError | None = None) -> None:
        self.result = result or LabCommandResult(stdout=b"", stderr=b"", exit_code=0)
        self.error = error
        self.calls: list[tuple[str, list[str]]] = []

    async def run(self, target: str, argv: Sequence[str]) -> LabCommandResult:
        self.calls.append((target, list(argv)))
        if self.error is not None:
            raise self.error
        return self.result
