# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ArtifactDirs:
    """The directories where tools keep the files they write during a run.

    Each tool area writes into its own subdirectory of one of them and names that subdirectory
    itself, so a new tool needs no change to the harness. Files under `run` survive a resume;
    files under `execution` belong to one launch or resume. Nothing creates these directories
    until a tool writes to them.
    """

    run: Path
    execution: Path
