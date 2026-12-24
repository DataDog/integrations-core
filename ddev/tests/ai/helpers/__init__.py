# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
from pathlib import Path

from ddev.ai.tools.core.artifacts import ArtifactDirs


def parse_result(data: str) -> tuple[dict, str | None]:
    """Split a tool result into its metadata and the inline body, or None when it was not inlined."""
    metadata, _, body = data.partition("\n\n")
    fields = json.loads(metadata)
    return fields, body if fields["body_inline"] else None


def make_artifact_dirs(root: Path) -> ArtifactDirs:
    """Artifact directories for one execution of a run rooted at `root`."""
    return ArtifactDirs(run=root / "artifacts", execution=root / "executions" / "test")
