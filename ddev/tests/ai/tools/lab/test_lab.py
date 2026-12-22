# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import sys
from pathlib import Path

import pytest

from ddev.ai.tools.lab.lab import DockerComposeLab, LabCommandResult, LabError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake docker is a POSIX script")

FAKE_DOCKER = """import json, os, sys, time
from pathlib import Path

state = Path(os.environ["FAKE_DOCKER_DIR"])
with (state / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "inspect":
    container = (state / "container").read_text()
    if container == "missing":
        sys.stderr.write("Error: No such container: " + sys.argv[-1] + "\\n")
        sys.exit(1)
    print("true" if container == "running" else "false")
    sys.exit(0)
time.sleep(float((state / "sleep").read_text()))
sys.stdout.buffer.write((state / "stdout").read_bytes())
sys.stderr.buffer.write((state / "stderr").read_bytes())
sys.exit(int((state / "exit_code").read_text()))
"""


class FakeDocker:
    def __init__(self, state: Path) -> None:
        self.state = state
        self.set(container="running")

    def set(
        self,
        *,
        container: str = "running",
        stdout: bytes = b"",
        stderr: bytes = b"",
        exit_code: int = 0,
        sleep: float = 0,
    ) -> None:
        (self.state / "container").write_text(container)
        (self.state / "stdout").write_bytes(stdout)
        (self.state / "stderr").write_bytes(stderr)
        (self.state / "exit_code").write_text(str(exit_code))
        (self.state / "sleep").write_text(str(sleep))

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in (self.state / "calls.jsonl").read_text().splitlines()]


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = tmp_path / "fake_docker.py"
    script.write_text(FAKE_DOCKER)
    # A launcher instead of a shebang, which cannot hold an interpreter path with spaces.
    docker = bin_dir / "docker"
    docker.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    docker.chmod(0o755)
    state = tmp_path / "docker_state"
    state.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("FAKE_DOCKER_DIR", str(state))
    return FakeDocker(state)


async def test_run_returns_exact_output_of_docker_exec_without_a_tty(fake_docker: FakeDocker):
    stdout = b"caf\xe9  col1\tcol2  \r\n\x00\xff"
    stderr = b"\xfewarning\n"
    fake_docker.set(stdout=stdout, stderr=stderr, exit_code=4)
    argv = ["varnishstat", "-j", "-n", "$(rm -rf /)"]

    result = await DockerComposeLab().run("varnish", argv)

    assert result == LabCommandResult(stdout=stdout, stderr=stderr, exit_code=4)
    # No -t or -i: a TTY would change what the binary prints.
    assert fake_docker.calls()[-1] == ["exec", "--", "varnish", *argv]


# Messages as real `docker exec` prints them: start failures on stdout, daemon errors on stderr.
MISSING_BINARY = b'OCI runtime exec failed: exec failed: unable to start container process: exec: "varnishstat": '
NOT_EXECUTABLE = b'OCI runtime exec failed: exec failed: unable to start container process: exec: "/etc": '


@pytest.mark.parametrize(
    ("stdout", "stderr", "exit_code", "message"),
    [
        pytest.param(
            MISSING_BINARY + b"executable file not found in $PATH\n",
            b"",
            127,
            "could not start the command",
            id="missing-binary",
        ),
        pytest.param(NOT_EXECUTABLE + b"permission denied\n", b"", 126, "could not start", id="not-executable"),
        pytest.param(
            b"", b"Error response from daemon: container abc is not running\n", 1, "could not run", id="daemon"
        ),
    ],
)
async def test_run_fails_when_docker_cannot_run_the_command(
    fake_docker: FakeDocker, stdout: bytes, stderr: bytes, exit_code: int, message: str
):
    fake_docker.set(stdout=stdout, stderr=stderr, exit_code=exit_code)

    with pytest.raises(LabError, match=message):
        await DockerComposeLab().run("varnish", ["varnishstat"])


@pytest.mark.parametrize(
    ("stdout", "stderr", "exit_code"),
    [
        pytest.param(b"", b"varnishstat: command failed\n", 127, id="command-exits-127"),
        pytest.param(b"OCI runtime exec failed\n", b"Error response from daemon:\n", 0, id="docker-like-text-exit-0"),
    ],
)
async def test_run_keeps_command_failures_and_output_as_data(
    fake_docker: FakeDocker, stdout: bytes, stderr: bytes, exit_code: int
):
    fake_docker.set(stdout=stdout, stderr=stderr, exit_code=exit_code)

    result = await DockerComposeLab().run("varnish", ["varnishstat"])

    assert result == LabCommandResult(stdout=stdout, stderr=stderr, exit_code=exit_code)


@pytest.mark.parametrize(
    ("container", "message"),
    [("missing", "not found: Error: No such container: varnish"), ("exited", "is not running")],
)
async def test_run_fails_without_executing_when_target_is_not_running(
    fake_docker: FakeDocker, container: str, message: str
):
    fake_docker.set(container=container)

    with pytest.raises(LabError, match=message):
        await DockerComposeLab().run("varnish", ["varnishstat"])

    assert [call[0] for call in fake_docker.calls()] == ["inspect"]


async def test_run_fails_when_command_times_out(fake_docker: FakeDocker):
    fake_docker.set(sleep=5)

    with pytest.raises(LabError, match="timed out after 0.2s"):
        await DockerComposeLab(timeout=0.2).run("varnish", ["varnishstat"])


async def test_run_fails_when_docker_is_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(LabError, match="Command not found: 'docker'"):
        await DockerComposeLab().run("varnish", ["varnishstat"])
