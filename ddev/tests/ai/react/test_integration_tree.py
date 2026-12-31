# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from pathlib import Path

from ddev.ai.react.integration_tree import COLLAPSE_ABOVE_FILES, MAX_TREE_LINES, integration_folder_context


def _touch(root: Path, *relative_paths: str) -> None:
    for relative in relative_paths:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def test_missing_folder_is_reported_as_not_existing_yet(tmp_path: Path):
    root = tmp_path / "my_integration"

    assert integration_folder_context(root).endswith(f"The integration folder `{root}` does not exist yet.")


def test_existing_folder_lists_its_files_without_noise(tmp_path: Path):
    root = tmp_path / "my_integration"
    _touch(
        root,
        "manifest.json",
        "datadog_checks/my_integration/check.py",
        "datadog_checks/my_integration/__pycache__/check.cpython-312.pyc",
        ".venv/bin/python",
    )

    context = integration_folder_context(root)

    assert "my_integration/\n  manifest.json\n  datadog_checks/\n    my_integration/\n      check.py\n" in context
    assert "__pycache__" not in context
    assert ".venv" not in context


def test_folders_with_many_files_collapse_into_one_line_counting_only_shown_files(tmp_path: Path):
    root = tmp_path / "my_integration"
    _touch(
        root,
        *(f"tests/fixtures/{i}.txt" for i in range(COLLAPSE_ABOVE_FILES + 3)),
        "tests/fixtures/__pycache__/cached.pyc",
        "tests/test_check.py",
    )

    context = integration_folder_context(root)

    assert f"    fixtures/ ({COLLAPSE_ABOVE_FILES + 3} files)\n" in context
    assert "0.txt" not in context
    assert "test_check.py" in context


def test_long_trees_are_capped(tmp_path: Path):
    root = tmp_path / "my_integration"
    _touch(root, *(f"file_{i:03}.txt" for i in range(MAX_TREE_LINES + 5)))

    context = integration_folder_context(root)

    assert "file_000.txt" in context
    assert f"file_{MAX_TREE_LINES + 4:03}.txt" not in context
    assert "... (5 more lines not shown)" in context
