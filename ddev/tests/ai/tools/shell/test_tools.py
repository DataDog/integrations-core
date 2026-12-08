# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.shell import grep
from ddev.ai.tools.shell.grep import GrepInput, GrepTool
from ddev.ai.tools.shell.list_files import ListFilesInput, ListFilesTool

from .helpers import make_proc

# ---------------------------------------------------------------------------
# Tool metadata
# ---------------------------------------------------------------------------


def test_grep_tool_meta(tmp_path) -> None:
    tool = GrepTool(FileAccessPolicy(write_root=tmp_path, integration_name="my_integration"))
    assert tool.name == "grep"
    assert GrepTool.timeout == 30


def test_list_files_tool_meta() -> None:
    tool = ListFilesTool()
    assert tool.name == "list_files"
    assert ListFilesTool.timeout == 30


# ---------------------------------------------------------------------------
# GrepTool
# ---------------------------------------------------------------------------


@pytest.fixture
def grep_tool(tmp_path) -> GrepTool:
    return GrepTool(FileAccessPolicy(write_root=tmp_path, integration_name="my_integration", deny_patterns=()))


@pytest.mark.parametrize("rg_path", ["/usr/local/bin/rg", None])
def test_grep_backend_lookup_is_cached_across_instances(
    rg_path: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    lookup = Mock(return_value=rg_path)
    monkeypatch.setattr(grep, "which", lookup)
    grep._ripgrep_path.cache_clear()
    try:
        policy = FileAccessPolicy(write_root=tmp_path, integration_name="my_integration")
        args = GrepInput(pattern="match", path=str(tmp_path / "file.txt"), recursive=False)
        assert GrepTool(policy).cmd(args)[0] == (rg_path or "grep")
        assert GrepTool(policy).cmd(args)[0] == (rg_path or "grep")
        lookup.assert_called_once_with("rg")
    finally:
        grep._ripgrep_path.cache_clear()


def rg_record(kind: str, path: Path, **fields: object) -> str:
    return json.dumps({"type": kind, "data": {"path": {"text": str(path)}, **fields}})


@pytest.mark.parametrize("rg_path", ["rg", None], ids=["ripgrep", "grep"])
async def test_grep_recursive_command_and_match_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rg_path: str | None
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(grep, "_ripgrep_path", lambda: rg_path)
    public, private = Path(".github/source.py"), Path("secrets/config.txt")
    policy = FileAccessPolicy(write_root=tmp_path / "sandbox", integration_name="demo", deny_patterns=("secrets/*",))
    if rg_path:
        stdout = "\n".join(
            [
                rg_record("match", public, line_number=2, lines={"text": "port 80\n"}),
                rg_record("end", public, binary_offset=None),
                rg_record("match", private, line_number=3, lines={"text": "secret port 123\n"}),
                rg_record("end", private, binary_offset=None),
            ]
        )
    else:
        stdout = f"{public}\x002:port 80\n{private}\x003:secret port 123\n"
    spawn = AsyncMock(return_value=make_proc(stdout=stdout.encode()))
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    pattern = r"\d+" if rg_path else "[0-9]+"

    result = await GrepTool(policy)(GrepInput(pattern=pattern, path="."))

    assert result.success
    assert result.data == f"{public}:2:port 80\n{private}: Read denied by policy"
    spawn.assert_awaited_once()
    args = spawn.call_args.args
    assert args[0] == (rg_path or "grep")
    assert args[-3:] == ("--", pattern, ".")
    if rg_path:
        assert "--hidden" in args and "--json" in args and "--no-ignore" not in args
        assert [args[i + 1] for i, arg in enumerate(args) if arg == "--glob"] == ["!.git/"]
    else:
        assert "-r" in args and "--null" in args
        assert {arg.removeprefix("--exclude-dir=") for arg in args if arg.startswith("--exclude-dir=")} == {
            ".git",
            ".venv",
            "venv",
            "node_modules",
            ".mypy_cache",
            ".ruff_cache",
            ".pytest_cache",
            "__pycache__",
            ".benchmarks",
            ".worktrees",
            "togo-executions",
        }


@pytest.mark.usefixtures("grep_only")
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (".", "./.ddev/config.txt:1:hit"),
        (".ddev", ".ddev/config.txt:1:hit"),
        (".ddev/togo-executions", ".ddev/togo-executions/run/http_responses/output.json:1:hit"),
        (".ddev/togo-executions/run/http_responses", ".ddev/togo-executions/run/http_responses/output.json:1:hit"),
    ],
)
async def test_grep_prunes_execution_artifacts_unless_explicitly_requested(
    grep_tool: GrepTool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, expected: str
):
    monkeypatch.chdir(tmp_path)
    for name in (".ddev/togo-executions/run/http_responses/output.json", ".ddev/config.txt"):
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("hit\n")

    result = await grep_tool(GrepInput(pattern="hit", path=path))

    assert result.success
    assert result.data is not None
    assert result.data.replace(os.sep, "/") == expected


# ---------------------------------------------------------------------------
# GrepTool post-filter — unit tests on the parsing/decision logic
# ---------------------------------------------------------------------------


def test_filter_stdout_keeps_allowed_lines(tmp_path) -> None:
    f = tmp_path / "ok.txt"
    f.write_text("x")
    tool = GrepTool(FileAccessPolicy(write_root=tmp_path, integration_name="my_integration", deny_patterns=()))
    raw = f"{f}\x0042:hello\n{f}\x0043:world\n"
    out = tool._filter_stdout(raw)
    assert out == f"{f}:42:hello\n{f}:43:world"


def test_filter_stdout_filters_denied_path_lines(tmp_path) -> None:
    write_root = tmp_path / "sandbox"
    # The NUL separator keeps a newline in the filename from masking the deny rule.
    secrets = tmp_path / "secrets\nfolder"
    leak = secrets / "leak.txt"
    public = tmp_path / "ok.txt"
    public.write_text("x")

    # write_root is a subdirectory; secrets/ and ok.txt are outside it, so deny patterns apply.
    policy = FileAccessPolicy(write_root=write_root, integration_name="my_integration", deny_patterns=(f"{secrets}/*",))
    tool = GrepTool(policy)
    raw = f"{leak}\x001:hit\n{public}\x002:hit\n"
    out = tool._filter_stdout(raw)
    assert f"{leak}: Read denied by policy" in out
    assert f"{public}:2:hit" in out


def test_filter_stdout_drops_lines_without_nul(tmp_path) -> None:
    """Defensive: stderr noise / malformed output is dropped, not passed through."""
    tool = GrepTool(FileAccessPolicy(write_root=tmp_path, integration_name="my_integration", deny_patterns=()))
    assert tool._filter_stdout("grep: something: Permission denied\n") == ""


def test_filter_ripgrep_stdout_preserves_path_policy_and_ignores_non_text_matches(tmp_path: Path):
    public = tmp_path / ("public\nsource.txt" if os.name == "posix" else "public.txt")
    private = tmp_path / "private" / "source.txt"
    binary = tmp_path / "image.dat"
    policy = FileAccessPolicy(
        write_root=tmp_path / "sandbox", integration_name="my_integration", deny_patterns=(f"{private.parent}/*",)
    )

    output = "\n".join(
        [
            rg_record("match", binary, line_number=1, lines={"text": "partial data\n"}),
            rg_record("end", binary, binary_offset=200),
            "search diagnostic (not a match record)",
            rg_record("match", private, line_number=2, lines={"text": "private match\n"}),
            rg_record("end", private, binary_offset=None),
            rg_record("match", public, line_number=3, lines={"text": "visible match\r\n"}),
            rg_record("end", public, binary_offset=None),
        ]
    )

    assert (
        GrepTool(policy)._filter_ripgrep_stdout(output) == f"{private}: Read denied by policy\n{public}:3:visible match"
    )


def test_filter_stdout_caches_per_filename(tmp_path, monkeypatch) -> None:
    f = tmp_path / "ok.txt"
    f.write_text("x")
    policy = FileAccessPolicy(write_root=tmp_path, integration_name="my_integration", deny_patterns=())
    calls = {"n": 0}
    real = policy.assert_readable

    def counting(p):
        calls["n"] += 1
        return real(p)

    monkeypatch.setattr(policy, "assert_readable", counting)
    tool = GrepTool(policy)
    raw = "".join(f"{f}\x00{i}:line\n" for i in range(10))
    tool._filter_stdout(raw)
    assert calls["n"] == 1


def test_filter_stdout_resolves_symlink_to_denied(tmp_path) -> None:
    write_root = tmp_path / "sandbox"
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    target = secrets / "real.txt"
    target.write_text("x")
    link = tmp_path / "link.txt"
    link.symlink_to(target)

    # secrets/ is outside write_root, so its deny pattern applies.
    policy = FileAccessPolicy(write_root=write_root, integration_name="my_integration", deny_patterns=(f"{secrets}/*",))
    tool = GrepTool(policy)
    raw = f"{link}\x001:hit\n"
    out = tool._filter_stdout(raw)
    assert out == f"{link}: Read denied by policy"


@pytest.mark.parametrize(
    ("pattern", "returncode", "stderr", "success", "retry"),
    [
        (r"^(ab)\1$", 2, "rg: regex parse error:\nerror: backreferences are not supported\n", True, True),
        ("^alpha$\n^beta$", 2, 'rg: the literal "\\n" is not allowed in a regex\n', True, True),
        ("(?:alpha|beta){10000000}", 2, "rg: compiled regex exceeds size limit of 104857600\n", True, True),
        ("absent", 1, "", True, False),
        ("needle", 2, "rg: input.txt: Permission denied\n", False, False),
        ("needle", 2, "rg: compiled regex exceeds size limit of 104857600: Permission denied\n", False, False),
    ],
)
async def test_grep_retries_only_regex_rejections(
    grep_tool: GrepTool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pattern: str,
    returncode: int,
    stderr: str,
    success: bool,
    retry: bool,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(grep, "_ripgrep_path", lambda: "rg")
    procs = [make_proc(returncode=returncode, stderr=stderr.encode())]
    if retry:
        procs.append(make_proc(stdout=b"./ok.txt\x001:abab\n"))
    spawn = AsyncMock(side_effect=procs)
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)

    result = await grep_tool(GrepInput(pattern=pattern, path="."))

    assert result.success == success
    assert [call.args[0] for call in spawn.await_args_list] == (["rg", "grep"] if retry else ["rg"])
    assert all(call.args[-3:] == ("--", pattern, ".") for call in spawn.await_args_list)
    assert result.data == ("./ok.txt:1:abab" if retry else stderr or "(no output)")


# ---------------------------------------------------------------------------
# ListFilesTool
# ---------------------------------------------------------------------------


@pytest.fixture
def list_files_tool() -> ListFilesTool:
    return ListFilesTool()


def test_list_files_cmd_non_recursive(list_files_tool: ListFilesTool):
    # non-recursive by default — maxdepth 1 present, mindepth before maxdepth
    cmd_default = list_files_tool.cmd(ListFilesInput(path="/tmp"))
    cmd_explicit = list_files_tool.cmd(ListFilesInput(path="/var", recursive=False))

    assert cmd_default == ["find", "/tmp", "-mindepth", "1", "-maxdepth", "1"]
    assert cmd_explicit == ["find", "/var", "-mindepth", "1", "-maxdepth", "1"]


def test_list_files_cmd_keeps_a_dash_path_from_becoming_a_find_option(list_files_tool: ListFilesTool):
    # GNU find would run `-delete` as an action and delete the listed files.
    cmd = list_files_tool.cmd(ListFilesInput(path="-delete"))
    assert cmd == ["find", "./-delete", "-mindepth", "1", "-maxdepth", "1"]


def test_list_files_cmd_recursive(list_files_tool: ListFilesTool):
    cmd = list_files_tool.cmd(ListFilesInput(path="/var", recursive=True))
    assert cmd == ["find", "/var", "-mindepth", "1"]
