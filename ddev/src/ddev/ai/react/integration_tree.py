# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Prompt block that shows an agent which files the run's integration folder already has."""

from __future__ import annotations

import os
from pathlib import Path

from ddev.ai.tools.shell.grep import EXCLUDED_DIRS

# A folder with more files than this directly inside it is shown as one line.
COLLAPSE_ABOVE_FILES = 20
# Longest tree shown; the rest is summarized in one line.
MAX_TREE_LINES = 120


def _count_files(directory: Path) -> int:
    total = 0
    for _, dirs, files in os.walk(directory):
        dirs[:] = [name for name in dirs if name not in EXCLUDED_DIRS]
        total += len(files)
    return total


def _tree_lines(root: Path) -> list[str]:
    lines: list[str] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in EXCLUDED_DIRS)
        directory = Path(current)
        depth = len(directory.relative_to(root).parts)
        if depth:
            if len(files) > COLLAPSE_ABOVE_FILES:
                lines.append(f"{'  ' * depth}{directory.name}/ ({_count_files(directory)} files)")
                dirs.clear()
                continue
            lines.append(f"{'  ' * depth}{directory.name}/")
        lines.extend(f"{'  ' * (depth + 1)}{name}" for name in sorted(files))
    return lines


def integration_folder_context(integration_root: Path) -> str:
    """Describe the integration folder for the prompt, as it is on disk right now."""
    if not integration_root.is_dir():
        return f"## Integration folder\n\nThe integration folder `{integration_root}` does not exist yet."

    lines = _tree_lines(integration_root)
    if len(lines) > MAX_TREE_LINES:
        lines = [*lines[:MAX_TREE_LINES], f"... ({len(lines) - MAX_TREE_LINES} more lines not shown)"]
    tree = "\n".join([f"{integration_root.name}/", *lines])
    return (
        "## Integration folder\n\n"
        f"The integration folder `{integration_root}` already contains these files:\n\n"
        f"```\n{tree}\n```"
    )
