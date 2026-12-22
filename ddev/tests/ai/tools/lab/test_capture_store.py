# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from pathlib import Path

import pytest

from ddev.ai.tools.lab.capture_store import CaptureStore, CaptureStoreError
from ddev.ai.tools.lab.lab import LabCommandResult


def capture_files(store: CaptureStore) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in store.root.iterdir()}


@pytest.mark.parametrize("failing_file", ["stats.txt", "stats.meta.json"])
def test_failed_replacement_keeps_the_earlier_capture_whole(
    store: CaptureStore, monkeypatch: pytest.MonkeyPatch, failing_file: str
):
    store.save("stats", target="varnish", argv=["varnishstat", "-1"], result=LabCommandResult(b"old\n", b"err\n", 1))
    before = capture_files(store)
    replace = Path.replace

    def fail_publishing(self: Path, target: Path) -> Path:
        if Path(target).name == failing_file and self.name.endswith(".tmp"):
            raise OSError("file is locked")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_publishing)

    with pytest.raises(CaptureStoreError, match="file is locked"):
        store.save("stats", target="varnish", argv=["varnishstat", "-j"], result=LabCommandResult(b"new\n", b"", 0))

    assert capture_files(store) == before
