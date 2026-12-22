# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .lab import LabCommandResult

CAPTURE_ID_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"
CAPTURE_SUFFIXES: Final = (".txt", ".stderr", ".meta.json")


class CaptureStoreError(Exception):
    """Raised when a capture cannot be saved or discarded."""


@dataclass(frozen=True)
class SavedCapture:
    paths: tuple[Path, ...]


class CaptureStore:
    """Keeps a run's lab captures as `<id>.txt`, `<id>.stderr` and `<id>.meta.json` in one directory.

    Files hold exactly what the command printed. `<id>.stderr` exists only when stderr is not empty.
    Saving an id again replaces its earlier capture, including a stale `<id>.stderr`. If the new capture
    cannot be saved whole, the earlier one is kept as it was.
    """

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root

    def save(self, capture_id: str, *, target: str, argv: Sequence[str], result: LabCommandResult) -> SavedCapture:
        stdout_path, stderr_path, record_path = self._paths(capture_id)
        record = {"target": target, "argv": list(argv), "exit_code": result.exit_code}
        contents = {stdout_path: result.stdout, record_path: (json.dumps(record, indent=2) + "\n").encode()}
        if result.stderr:
            contents[stderr_path] = result.stderr
        paths = (stdout_path, stderr_path, record_path)
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            for path, data in contents.items():
                _tmp(path).write_bytes(data)
        except OSError as e:
            _remove(_tmp(path) for path in contents)
            raise CaptureStoreError(f"Cannot save capture {capture_id!r}: {e}") from e
        # Move the earlier capture aside before publishing, so a failure can put it back whole
        # instead of leaving new output next to the old command record or stderr.
        backed_up: list[Path] = []
        published: list[Path] = []
        try:
            for path in paths:
                if path.exists():
                    path.replace(_backup(path))
                    backed_up.append(path)
            for path in contents:
                _tmp(path).replace(path)
                published.append(path)
        except OSError as e:
            _remove(published)
            for path in backed_up:
                _backup(path).replace(path)
            _remove(_tmp(path) for path in contents)
            raise CaptureStoreError(f"Cannot save capture {capture_id!r}: {e}") from e
        _remove(_backup(path) for path in backed_up)
        return SavedCapture(paths=tuple(path for path in paths if path in contents))

    def discard(self, capture_id: str) -> list[Path]:
        """Delete the files of one capture and return them; raise if it has none."""
        removed: list[Path] = []
        try:
            for path in self._paths(capture_id):
                if path.is_file():
                    path.unlink()
                    removed.append(path)
        except OSError as e:
            raise CaptureStoreError(f"Cannot discard capture {capture_id!r}: {e}") from e
        if not removed:
            raise CaptureStoreError(f"No capture with id {capture_id!r} in {self._root}")
        return removed

    def _paths(self, capture_id: str) -> tuple[Path, Path, Path]:
        # Tool inputs are validated already; this keeps any other caller from leaving the directory.
        if not re.fullmatch(CAPTURE_ID_PATTERN, capture_id):
            raise CaptureStoreError(f"Invalid capture id {capture_id!r}")
        stdout_path, stderr_path, record_path = (self._root / f"{capture_id}{suffix}" for suffix in CAPTURE_SUFFIXES)
        return stdout_path, stderr_path, record_path


def _tmp(path: Path) -> Path:
    return path.with_name(f".{path.name}.tmp")


def _backup(path: Path) -> Path:
    return path.with_name(f".{path.name}.bak")


def _remove(paths: Iterable[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)
