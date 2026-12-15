# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .lab import LabCommandResult

CAPTURE_ID_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"
CAPTURE_SUFFIXES: Final = (".txt", ".stderr", ".json")


class CaptureStoreError(Exception):
    """Raised when a capture cannot be saved or discarded."""


@dataclass(frozen=True)
class SavedCapture:
    paths: tuple[Path, ...]


class CaptureStore:
    """Keeps a run's lab captures as `<id>.txt`, `<id>.stderr` and `<id>.json` in one directory.

    Files hold exactly what the command printed. `<id>.stderr` exists only when stderr is not empty.
    Saving an id again replaces its earlier capture, including a stale `<id>.stderr`.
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
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            # Write everything first, then swap it in, so a failed write never leaves a mixed capture.
            for path, data in contents.items():
                _tmp(path).write_bytes(data)
            for path in contents:
                _tmp(path).replace(path)
            if not result.stderr:
                stderr_path.unlink(missing_ok=True)
        except OSError as e:
            for path in contents:
                _tmp(path).unlink(missing_ok=True)
            raise CaptureStoreError(f"Cannot save capture {capture_id!r}: {e}") from e
        return SavedCapture(paths=tuple(path for path in (stdout_path, stderr_path, record_path) if path in contents))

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
