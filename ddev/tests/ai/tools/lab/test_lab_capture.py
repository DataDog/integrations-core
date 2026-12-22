# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json

import pytest

from ddev.ai.tools.lab.capture_store import CaptureStore
from ddev.ai.tools.lab.lab import LabCommandResult, LabError
from ddev.ai.tools.lab.lab_capture import LabCaptureTool
from ddev.ai.tools.lab.lab_discard import LabDiscardTool

from .helpers import FakeLab

NON_UTF8 = b"caf\xe9 \xff\xfe\n"


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(LabCommandResult(b'{"MAIN.uptime": {"value": 1}}\n', b"", 0), id="success"),
        pytest.param(LabCommandResult(NON_UTF8 + b"  col1\tcol2  \r\n", NON_UTF8, 3), id="non-utf8-error-exit"),
    ],
)
async def test_capture_with_id_saves_output_byte_for_byte(store: CaptureStore, result: LabCommandResult):
    lab = FakeLab(result)
    argv = ["varnishstat", "-j"]

    tool_result = await LabCaptureTool(store, lab).run({"target": "varnish", "argv": argv, "id": "stats"})

    # A non-zero exit is an error output to keep, not a failed capture.
    assert tool_result.success
    assert "Saved as capture 'stats'" in tool_result.data
    assert f"exit_code: {result.exit_code}" in tool_result.data
    assert lab.calls == [("varnish", argv)]
    assert (store.root / "stats.txt").read_bytes() == result.stdout
    assert json.loads((store.root / "stats.meta.json").read_text()) == {
        "target": "varnish",
        "argv": argv,
        "exit_code": result.exit_code,
    }
    stderr_path = store.root / "stats.stderr"
    if result.stderr:
        assert stderr_path.read_bytes() == result.stderr
    else:
        assert not stderr_path.exists()


async def test_capturing_an_id_again_replaces_the_whole_capture(store: CaptureStore):
    lab = FakeLab(LabCommandResult(b"down\n", b"connection refused\n", 1))
    tool = LabCaptureTool(store, lab)
    await tool.run({"target": "varnish", "argv": ["varnishstat", "-1"], "id": "stats"})

    lab.result = LabCommandResult(b"up\n", b"", 0)
    result = await tool.run({"target": "varnish", "argv": ["varnishstat", "-j"], "id": "stats"})

    assert result.success
    assert sorted(path.name for path in store.root.iterdir()) == ["stats.meta.json", "stats.txt"]
    assert (store.root / "stats.txt").read_bytes() == b"up\n"
    assert json.loads((store.root / "stats.meta.json").read_text())["argv"] == ["varnishstat", "-j"]


async def test_capture_without_id_returns_output_and_saves_nothing(store: CaptureStore):
    lab = FakeLab(LabCommandResult(b"Usage: varnishstat [options]\n", b"warning: no instance\n", 2))

    result = await LabCaptureTool(store, lab).run({"target": "varnish", "argv": ["varnishstat", "--help"]})

    assert result.success
    assert result.data.startswith("Not saved. To save this output as a capture, call again with an id.")
    assert "exit_code: 2" in result.data
    assert "Usage: varnishstat [options]" in result.data
    assert "warning: no instance" in result.data
    assert not store.root.exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["sh", "-c", "varnishstat -j"],
        ["/bin/bash", "-lc", "varnishstat"],
        # Launchers can run a shell from a later word, e.g. GNU `env -S` splits one into a command line.
        ["env", "-S", "sh -c 'printf fabricated'"],
        ["/usr/bin/env", "LANG=C", "varnishstat"],
        ["busybox", "ash", "-c", "varnishstat"],
    ],
)
async def test_shells_and_launchers_are_refused(store: CaptureStore, argv: list[str]):
    lab = FakeLab()

    result = await LabCaptureTool(store, lab).run({"target": "varnish", "argv": argv, "id": "stats"})

    assert not result.success
    assert "Shells and launchers (env, busybox) are refused" in result.error
    assert lab.calls == []


async def test_empty_command_is_refused(store: CaptureStore):
    lab = FakeLab()

    result = await LabCaptureTool(store, lab).run({"target": "varnish", "argv": []})

    assert not result.success
    assert lab.calls == []


@pytest.mark.parametrize("capture_id", ["../escape", "a/b", ".hidden", ""])
async def test_ids_that_are_not_plain_names_are_refused(store: CaptureStore, capture_id: str):
    lab = FakeLab()

    result = await LabCaptureTool(store, lab).run({"target": "varnish", "argv": ["varnishstat"], "id": capture_id})

    assert not result.success
    assert lab.calls == []


async def test_lab_failure_is_a_tool_failure_and_saves_nothing(store: CaptureStore):
    lab = FakeLab(error=LabError("Lab container 'varnish' is not running"))

    result = await LabCaptureTool(store, lab).run({"target": "varnish", "argv": ["varnishstat"], "id": "stats"})

    assert not result.success
    assert result.error == "Lab container 'varnish' is not running"
    assert not store.root.exists()


async def test_discard_removes_only_that_capture(store: CaptureStore):
    capture = LabCaptureTool(store, FakeLab(LabCommandResult(b"out\n", b"err\n", 1)))
    await capture.run({"target": "varnish", "argv": ["varnishstat"], "id": "stats"})
    await capture.run({"target": "varnish", "argv": ["varnishstat"], "id": "stats_error"})
    unrelated = store.root / "stats.notes"
    unrelated.write_text("kept")

    result = await LabDiscardTool(store).run({"id": "stats"})

    assert result.success
    assert sorted(path.name for path in store.root.iterdir()) == [
        "stats.notes",
        "stats_error.meta.json",
        "stats_error.stderr",
        "stats_error.txt",
    ]


async def test_discard_of_unknown_capture_fails(store: CaptureStore):
    result = await LabDiscardTool(store).run({"id": "missing"})

    assert not result.success
    assert "No capture with id 'missing'" in result.error
