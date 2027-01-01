# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
import subprocess
from unittest import mock

import pytest

from datadog_checks.base.stubs.os_wrapper import METHOD_NAMES, MockOSWrapper

pytestmark = pytest.mark.unit


def test_methods_are_mocks():
    fake = MockOSWrapper()
    for name in METHOD_NAMES:
        assert isinstance(getattr(fake, name), mock.MagicMock)

    # Unconfigured subprocess methods stay bare MagicMocks: callable and recording.
    fake.which("ls")
    fake.which.assert_called_with("ls")


def test_add_file_predicates_and_read():
    fake = MockOSWrapper()
    fake.add_file("/etc/app/conf.yaml", "key: value")

    assert fake.exists("/etc/app/conf.yaml") is True
    assert fake.isfile("/etc/app/conf.yaml") is True
    assert fake.isdir("/etc/app/conf.yaml") is False
    assert fake.getsize("/etc/app/conf.yaml") == len("key: value")

    with fake.open("/etc/app/conf.yaml") as f:
        assert f.read() == "key: value"


def test_add_file_registers_parent_dirs():
    fake = MockOSWrapper()
    fake.add_file("/a/b/c.txt", "x")

    assert fake.isdir("/a") is True
    assert fake.isdir("/a/b") is True
    assert fake.exists("/a/b") is True
    assert fake.listdir("/a/b") == ["c.txt"]


def test_trailing_slash_normalized():
    fake = MockOSWrapper()
    fake.add_dir("/data/")
    assert fake.isdir("/data") is True
    assert fake.isdir("/data/") is True


def test_open_read_missing_file_raises():
    fake = MockOSWrapper()
    with pytest.raises(FileNotFoundError):
        fake.open("/nope")


def test_open_binary_read():
    fake = MockOSWrapper()
    fake.add_file("/blob", b"\x00\x01\x02")
    with fake.open("/blob", "rb") as f:
        assert f.read() == b"\x00\x01\x02"


def test_open_write_captures_content():
    fake = MockOSWrapper()
    with fake.open("/out.txt", "w") as f:
        f.write("hello")
    assert fake.get_file("/out.txt") == "hello"


def test_open_append_preserves_existing():
    fake = MockOSWrapper()
    fake.add_file("/log", "line1\n")
    with fake.open("/log", "a") as f:
        f.write("line2\n")
    assert fake.get_file("/log") == "line1\nline2\n"


def test_open_is_line_iterable():
    fake = MockOSWrapper()
    fake.add_file("/status", "NSpid:\t42 7\nName:\tx\n")
    with fake.open("/status") as f:
        lines = list(f)
    assert lines[0].startswith("NSpid:")


def test_listdir_lists_files_and_dirs():
    fake = MockOSWrapper()
    fake.add_file("/base/f1", "")
    fake.add_dir("/base/sub")
    assert fake.listdir("/base") == ["f1", "sub"]


def test_listdir_missing_dir_raises():
    fake = MockOSWrapper()
    with pytest.raises(FileNotFoundError):
        fake.listdir("/missing")


def test_scandir_is_context_manager_with_entries():
    fake = MockOSWrapper()
    fake.add_file("/proc/42/status", "")
    fake.add_dir("/proc/42")

    with fake.scandir("/proc") as entries:
        names = {(e.name, e.is_dir()) for e in entries}
    assert ("42", True) in names


def test_walk_traverses_tree():
    fake = MockOSWrapper()
    fake.add_file("/root/a.txt", "")
    fake.add_file("/root/sub/b.txt", "")

    walked = {dirpath: (sorted(dirs), sorted(files)) for dirpath, dirs, files in fake.walk("/root")}
    assert walked["/root"] == (["sub"], ["a.txt"])
    assert walked["/root/sub"] == ([], ["b.txt"])


def test_set_command_output_get_subprocess_output():
    fake = MockOSWrapper()
    fake.set_command_output("netstat -i", stdout="iface data", returncode=0)

    out, err, code = fake.get_subprocess_output("netstat -i", None)
    assert (out, err, code) == ("iface data", "", 0)


def test_set_command_output_matches_list_command():
    fake = MockOSWrapper()
    fake.set_command_output(["ps", "aux"], stdout="procs")
    out, _, _ = fake.get_subprocess_output(["ps", "aux"], None)
    assert out == "procs"


def test_set_command_output_run_returns_completed_process():
    fake = MockOSWrapper()
    fake.set_command_output("lparstat -m", stdout="mem", returncode=0)

    proc = fake.run(["lparstat", "-m"], text=True)
    assert isinstance(proc, subprocess.CompletedProcess)
    assert proc.returncode == 0
    assert proc.stdout == "mem"


def test_run_bytes_when_not_text():
    fake = MockOSWrapper()
    fake.set_command_output("lparstat -m", stdout="mem")
    proc = fake.run(["lparstat", "-m"])
    assert proc.stdout == b"mem"


def test_method_names_covers_the_full_interface_surface():
    """Guard against drift between the real interface and the stub.

    A method added to OSWrapper but missing here is not redirected by the
    `mock_os` fixture, so a test using the fixture would silently
    reach the real filesystem instead of the fake.
    """
    from datadog_checks.base.utils.os_wrapper import OSWrapper

    real = {name for name in dir(OSWrapper) if not name.startswith("_") and callable(getattr(OSWrapper, name))}
    assert set(METHOD_NAMES) == real


def test_glob_is_backed_by_the_in_memory_filesystem():
    fake = MockOSWrapper()
    fake.add_files({"/etc/dd/a.conf": "", "/etc/dd/b.conf": "", "/etc/dd/c.txt": ""})
    assert sorted(fake.glob("/etc/dd/*.conf")) == ["/etc/dd/a.conf", "/etc/dd/b.conf"]


def test_glob_returns_empty_when_nothing_matches():
    fake = MockOSWrapper()
    fake.add_file("/etc/dd/a.conf")
    assert fake.glob("/etc/dd/*.nope") == []


def test_walk_yields_the_registered_paths_verbatim():
    """Traversal must not re-join child paths.

    Re-joining with os.path.join emits a backslash on Windows while the
    registered keys use forward slashes, so the yielded dirpath stops matching
    the key the test registered.
    """
    fake = MockOSWrapper()
    fake.add_file("/root/sub/deep/c.txt", "")
    dirpaths = [dirpath for dirpath, _, _ in fake.walk("/root")]
    assert dirpaths == ["/root", "/root/sub", "/root/sub/deep"]
    assert all("\\" not in p for p in dirpaths)


def test_glob_depth_is_separator_agnostic():
    """`*` must not cross a separator regardless of the platform's os.sep."""
    fake = MockOSWrapper()
    fake.add_files({"/etc/dd/a.conf": "", "/etc/dd/sub/b.conf": ""})
    assert fake.glob("/etc/dd/*.conf") == ["/etc/dd/a.conf"]
    assert sorted(fake.glob("/etc/dd/**/*.conf", recursive=True)) == [
        "/etc/dd/a.conf",
        "/etc/dd/sub/b.conf",
    ]


@pytest.fixture
def windows_path_semantics(monkeypatch):
    """Make os.path behave as it does on Windows, on any host.

    The double is keyed by the paths callers register, which use forward
    slashes. Two Windows-only defects came from letting the platform separator
    into that key space, and neither was reproducible on POSIX. Simulating
    ntpath keeps that regression covered without a Windows runner.
    """
    import ntpath

    monkeypatch.setattr(os, 'path', ntpath)
    monkeypatch.setattr(os, 'sep', '\\')
    monkeypatch.setattr(os, 'altsep', '/')


def test_walk_under_windows_path_semantics(windows_path_semantics):
    fake = MockOSWrapper()
    fake.add_file("/root/a.txt", "")
    fake.add_file("/root/sub/b.txt", "")
    fake.add_file("/root/sub/deep/c.txt", "")

    walked = {d: (sorted(dirs), sorted(files)) for d, dirs, files in fake.walk("/root")}
    assert sorted(walked) == ["/root", "/root/sub", "/root/sub/deep"]
    assert walked["/root"] == (["sub"], ["a.txt"])
    assert walked["/root/sub"] == (["deep"], ["b.txt"])


def test_glob_under_windows_path_semantics(windows_path_semantics):
    fake = MockOSWrapper()
    fake.add_files({"/etc/dd/a.conf": "", "/etc/dd/sub/b.conf": "", "/etc/dd/c.txt": ""})
    assert fake.glob("/etc/dd/*.conf") == ["/etc/dd/a.conf"]
    assert sorted(fake.glob("/etc/dd/**/*.conf", recursive=True)) == [
        "/etc/dd/a.conf",
        "/etc/dd/sub/b.conf",
    ]


def test_listing_under_windows_path_semantics(windows_path_semantics):
    fake = MockOSWrapper()
    fake.add_file("/root/a.txt", "")
    fake.add_file("/root/sub/b.txt", "")
    assert fake.listdir("/root") == ["a.txt", "sub"]
    with fake.scandir("/root") as entries:
        assert sorted(e.name for e in entries) == ["a.txt", "sub"]


def test_run_with_check_raises_for_registered_failure():
    fake = MockOSWrapper()
    fake.set_command_output(['tool'], returncode=1)

    with pytest.raises(subprocess.CalledProcessError):
        fake.run(['tool'], check=True)


@pytest.mark.parametrize('method', ['exists', 'isfile', 'isdir', 'islink'])
def test_explicit_return_value_overrides_the_in_memory_filesystem(method):
    fake = MockOSWrapper()
    getattr(fake, method).return_value = True

    assert getattr(fake, method)('/unregistered') is True


def test_reading_return_value_keeps_the_filesystem_backing():
    """Inspecting a mock, e.g. in an assertion helper, must not turn the fake filesystem off."""
    fake = MockOSWrapper()
    fake.add_file("/etc/app.conf", "x")

    fake.exists.return_value  # noqa: B018

    assert fake.exists("/etc/app.conf") is True
    assert fake.exists("/missing") is False


def test_file_symlink_is_followed():
    fake = MockOSWrapper()
    fake.add_file("/data/real.conf", "x")
    fake.add_symlink("/etc/app.conf", "/data/real.conf")

    assert fake.islink("/etc/app.conf") is True
    assert fake.exists("/etc/app.conf") is True
    assert fake.isfile("/etc/app.conf") is True
    assert fake.getsize("/etc/app.conf") == 1
    with fake.open("/etc/app.conf") as f:
        assert f.read() == "x"


def test_directory_symlink_is_followed_in_paths():
    fake = MockOSWrapper()
    fake.add_file("/data/conf.d/app.yaml", "y")
    fake.add_symlink("/etc/conf.d", "/data/conf.d")

    assert fake.isdir("/etc/conf.d") is True
    assert fake.listdir("/etc/conf.d") == ["app.yaml"]
    assert [entry.path for entry in fake.scandir("/etc/conf.d")] == ["/etc/conf.d/app.yaml"]
    with fake.open("/etc/conf.d/app.yaml") as f:
        assert f.read() == "y"


def test_dangling_symlink_does_not_exist():
    fake = MockOSWrapper()
    fake.add_symlink("/etc/broken")

    assert fake.islink("/etc/broken") is True
    assert fake.exists("/etc/broken") is False
    with pytest.raises(FileNotFoundError):
        fake.open("/etc/broken")


def test_symlink_loop_does_not_hang():
    fake = MockOSWrapper()
    fake.add_symlink("/a", "/b")
    fake.add_symlink("/b", "/a")

    assert fake.exists("/a") is False


def test_binary_writes_are_captured_and_append_to_text_content():
    fake = MockOSWrapper()
    fake.add_file("/var/log/app.log", "a")

    with fake.open("/var/log/app.log", "ab") as f:
        f.write(b"b")
    with fake.open("/var/run/app.pid", "wb") as f:
        f.write(b"42")

    assert fake.get_file("/var/log/app.log") == b"ab"
    assert fake.get_file("/var/run/app.pid") == b"42"


def test_walk_bottom_up_yields_children_before_parents():
    fake = MockOSWrapper()
    fake.add_file("/root/sub/f.txt")

    assert [entry[0] for entry in fake.walk("/root", topdown=False)] == ["/root/sub", "/root"]


def test_unregistered_command_raises_instead_of_returning_a_mock():
    fake = MockOSWrapper()
    fake.set_command_output("known", stdout="x")

    with pytest.raises(KeyError, match="unknown"):
        fake.get_subprocess_output("unknown", None)
