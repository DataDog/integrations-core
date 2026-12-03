# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import os
from pathlib import Path
from shutil import which
from unittest.mock import AsyncMock, Mock

import pytest

from ddev.ai.tools.core.types import ToolResult
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.shell import grep
from ddev.ai.tools.shell.base import CommandResult
from ddev.ai.tools.shell.grep import GrepInput, GrepTool
from ddev.ai.tools.shell.list_files import ListFilesInput, ListFilesTool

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


@pytest.mark.usefixtures("grep_backend")
async def test_grep_skips_generated_directories_but_searches_hidden_and_ignored_source(
    grep_tool: GrepTool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".gitignore").write_text("ignored.txt\n")
    included = (".github/workflows/ci.yml", ".ddev/settings.toml", "package/ai-runs/source.txt", "ignored.txt")
    excluded = (
        ".git",
        ".venv",
        "venv",
        "node_modules",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "__pycache__",
        ".benchmarks",
        ".ddev/ai-runs",
    )
    pattern = "'abc; \"'"
    for name in (*included, *(f"nested/{directory}/artifact.txt" for directory in excluded), ".git/config"):
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"first line\ntoken={pattern}\n")

    result = await grep_tool(GrepInput(pattern=pattern, path="."))

    assert result.success is True
    assert result.data is not None
    assert set(result.data.replace(os.sep, "/").splitlines()) == {f"./{name}:2:token={pattern}" for name in included}


@pytest.mark.usefixtures("grep_backend")
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (".ddev", ".ddev/config.txt:1:hit"),
        (".ddev/ai-runs", "(no output)"),
        (".ddev/ai-runs/output.txt", ".ddev/ai-runs/output.txt:1:hit"),
    ],
)
async def test_grep_prunes_run_directory_but_can_search_an_explicit_file(
    grep_tool: GrepTool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, expected: str
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ddev/ai-runs").mkdir(parents=True)
    (tmp_path / ".ddev/ai-runs/output.txt").write_text("hit\n")
    (tmp_path / ".ddev/config.txt").write_text("hit\n")

    result = await grep_tool(GrepInput(pattern="hit", path=path))

    assert result.success is True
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

    def record(kind: str, path: Path, **fields: object) -> str:
        return json.dumps({"type": kind, "data": {"path": {"text": str(path)}, **fields}})

    output = "\n".join(
        [
            record("match", binary, line_number=1, lines={"text": "partial data\n"}),
            record("end", binary, binary_offset=200),
            "search diagnostic (not a match record)",
            record("match", private, line_number=2, lines={"text": "private match\n"}),
            record("end", private, binary_offset=None),
            record("match", public, line_number=3, lines={"text": "visible match\r\n"}),
            record("end", public, binary_offset=None),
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


@pytest.mark.usefixtures("grep_backend")
async def test_grep_no_matches_returns_success(grep_tool: GrepTool, tmp_path: Path):
    (tmp_path / "input.txt").write_text("unrelated\n")

    result = await grep_tool(GrepInput(pattern="nomatch", path=str(tmp_path)))

    assert result.success is True
    assert result.data == "(no output)"


@pytest.mark.parametrize("pattern", ["beta", r"^(alpha|beta)[0123456789]{1,2}\.txt$"])
async def test_grep_uses_ripgrep_for_shared_patterns(
    grep_tool: GrepTool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str
):
    rg = which("rg")
    if rg is None:
        pytest.skip("ripgrep is not installed")
    monkeypatch.setattr(grep, "_ripgrep_path", lambda: rg)
    monkeypatch.setattr(grep, "run_command", AsyncMock(side_effect=AssertionError("ran fallback grep")))
    target = tmp_path / "input.txt"
    target.write_text("alpha.md\nbeta2.txt\n")

    result = await grep_tool(GrepInput(pattern=pattern, path=str(target), recursive=False))

    assert result.success
    assert result.data is not None
    assert result.data.splitlines() == ["2:beta2.txt"]


@pytest.mark.parametrize(
    ("pattern", "contents", "expected"),
    [
        (r"^(ab)\1$", "abac\nabab\n", ["2:abab"]),
        # Use ASCII data so this also runs where the shell lacks a UTF-8 locale.
        ("^[a[:alpha:]]+$", "alpha\n4\n", ["1:alpha"]),
        ("^[a-z]+$", "alpha\n4\n", ["1:alpha"]),
        ("^alpha$\n^beta$", "alpha\nbeta\ngamma\n", ["1:alpha", "2:beta"]),
        (r"^foo[\/]bar$", "foo/bar\nfoo\\bar\nunrelated\n", ["1:foo/bar", r"2:foo\bar"]),
    ],
)
async def test_grep_preserves_ere_patterns_outside_shared_subset(
    grep_tool: GrepTool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pattern: str,
    contents: str,
    expected: list[str],
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(grep, "_ripgrep_path", lambda: "rg")
    monkeypatch.setattr(grep, "run_command_with_status", AsyncMock(side_effect=AssertionError("ran ripgrep")))
    (tmp_path / "input.txt").write_text(contents)

    result = await grep_tool(GrepInput(pattern=pattern, path="."))

    assert result.success
    assert result.data is not None
    matches = [line.partition(":") for line in result.data.splitlines()]
    assert [(path.replace(os.sep, "/"), match) for path, _, match in matches] == [
        ("./input.txt", match) for match in expected
    ]


@pytest.mark.parametrize("recursive", [True, False])
async def test_grep_does_not_strip_bom_or_decode_utf16(
    grep_tool: GrepTool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recursive: bool
):
    rg = which("rg")
    if rg is None:
        pytest.skip("ripgrep is not installed")
    monkeypatch.setattr(grep, "_ripgrep_path", lambda: rg)
    target = tmp_path / "input.txt"
    inputs = GrepInput(pattern="^needle", path=str(target), recursive=recursive)
    for encoding in ("utf-8-sig", "utf-16"):
        target.write_bytes("needle café\n".encode(encoding))
        result = await grep_tool(inputs)
        assert result.success and result.data == "(no output)"

    target.write_text("needle café\n", encoding="utf-8")
    result = await grep_tool(inputs)
    assert result.success and result.data is not None
    prefix = f"{target.as_posix()}:" if recursive else ""
    assert result.data.replace(os.sep, "/").splitlines() == [f"{prefix}1:needle café"]


@pytest.mark.parametrize(
    ("returncode", "stderr", "success", "retry"),
    [
        (2, "rg: regex could not be compiled with either the default regex engine or with PCRE2.\n", True, True),
        (1, "", True, False),
        (2, "rg: input.txt: Permission denied\n", False, False),
    ],
)
async def test_grep_retries_only_regex_rejections_and_keeps_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int, stderr: str, success: bool, retry: bool
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(grep, "_ripgrep_path", lambda: "rg")
    # Simulate regex compilation failure or another exit without depending on the installed rg.
    ripgrep = AsyncMock(
        return_value=CommandResult(ToolResult(success=False, data=stderr or "(no output)"), returncode, stderr)
    )
    monkeypatch.setattr(grep, "run_command_with_status", ripgrep)
    (tmp_path / "ok.txt").write_text("abab\n")
    (tmp_path / "denied.txt").write_text("abab\n")
    policy = FileAccessPolicy(
        write_root=tmp_path / "sandbox", integration_name="my_integration", deny_patterns=("denied.txt",)
    )

    result = await GrepTool(policy)(GrepInput(pattern="^abab$", path="."))

    assert result.success == success
    if retry:
        assert result.data is not None
        assert set(result.data.replace(os.sep, "/").splitlines()) == {
            "./ok.txt:1:abab",
            "./denied.txt: Read denied by policy",
        }
    else:
        assert result.data == (stderr or "(no output)")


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


def test_list_files_cmd_recursive(list_files_tool: ListFilesTool):
    cmd = list_files_tool.cmd(ListFilesInput(path="/var", recursive=True))
    assert cmd == ["find", "/var", "-mindepth", "1"]
