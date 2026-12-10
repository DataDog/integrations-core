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


def _entries(directory: Path) -> tuple[list[Path], list[Path]]:
    """Return the (subdirectories, files) of `directory`, sorted, without the excluded folders."""
    dirs: list[Path] = []
    files: list[Path] = []
    with os.scandir(directory) as scan:
        for entry in scan:
            if entry.is_dir(follow_symlinks=False):
                if entry.name not in EXCLUDED_DIRS:
                    dirs.append(Path(entry.path))
            else:
                files.append(Path(entry.path))
    return sorted(dirs), sorted(files)


def _count_files(directory: Path) -> int:
    dirs, files = _entries(directory)
    return len(files) + sum(_count_files(subdirectory) for subdirectory in dirs)


def _tree_lines(directory: Path, depth: int) -> list[str]:
    indent = "  " * depth
    dirs, files = _entries(directory)
    lines: list[str] = []
    for subdirectory in dirs:
        if len(_entries(subdirectory)[1]) > COLLAPSE_ABOVE_FILES:
            lines.append(f"{indent}{subdirectory.name}/ ({_count_files(subdirectory)} files)")
        else:
            lines.append(f"{indent}{subdirectory.name}/")
            lines.extend(_tree_lines(subdirectory, depth + 1))
    lines.extend(f"{indent}{file.name}" for file in files)
    return lines


def integration_folder_context(integration_root: Path) -> str:
    """Describe the integration folder for the prompt, as it is on disk right now."""
    if not integration_root.is_dir():
        return f"## Integration folder\n\nThe integration folder `{integration_root}` does not exist yet."

    lines = _tree_lines(integration_root, 1)
    if len(lines) > MAX_TREE_LINES:
        lines = [*lines[:MAX_TREE_LINES], f"... ({len(lines) - MAX_TREE_LINES} more lines not shown)"]
    tree = "\n".join([f"{integration_root.name}/", *lines])
    return (
        "## Integration folder\n\n"
        f"The integration folder `{integration_root}` already contains these files:\n\n"
        f"```\n{tree}\n```\n\n"
        "They exist: edit them, or replace them with `create_file` and `replace_if_existing`. "
        "Do not create them as new files."
    )
