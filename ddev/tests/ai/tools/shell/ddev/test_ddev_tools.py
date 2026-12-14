# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import shlex

import pytest

from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.shell.ddev.create import DdevCreateTool
from ddev.ai.tools.shell.ddev.ddev_lint import DdevLintInput, DdevLintTool
from ddev.ai.tools.shell.ddev.ddev_test import DdevTestInput, DdevTestTool
from ddev.ai.tools.shell.ddev.env_show import DdevEnvShowTool, EnvShowInput
from ddev.ai.tools.shell.ddev.env_start import DdevEnvStartTool, EnvStartInput
from ddev.ai.tools.shell.ddev.env_stop import DdevEnvStopTool, EnvStopInput
from ddev.ai.tools.shell.ddev.env_test import DdevEnvTestTool, EnvTestInput
from ddev.ai.tools.shell.ddev.release_changelog import DdevReleaseChangelogTool, ReleaseChangelogInput
from ddev.ai.tools.shell.ddev.validate import DdevValidateInput, DdevValidateTool

# --- ddev create ---


def test_create_cmd_scaffolds_the_run_integration_without_color(tmp_path):
    # The tool has no name input: the display name comes from the run's policy, verbatim, so an agent
    # cannot scaffold a differently named folder. `ddev create` normalizes it for the directory.
    policy = FileAccessPolicy(write_root=tmp_path, integration_name="HPE Aruba Edge")
    cmd = DdevCreateTool(policy).cmd(BaseToolInput())
    assert cmd == ["ddev", "--no-color", "--no-interactive", "create", "check", "HPE Aruba Edge"]


# --- ddev test ---


def test_ddev_test_cmd_no_flags():
    cmd = DdevTestTool().cmd(DdevTestInput(integration="mycheck"))
    assert cmd == ["ddev", "--no-interactive", "test", "mycheck"]


def test_ddev_test_cmd_pytest_args():
    pytest_args = ["-k", "not integration and not e2e", "-v"]
    cmd = DdevTestTool().cmd(DdevTestInput(integration="mycheck", pytest_args=pytest_args))
    assert cmd[:-1] == ["ddev", "--no-interactive", "test", "mycheck", "--pytest-args"]
    assert shlex.split(cmd[-1]) == pytest_args


# --- ddev lint ---


def test_ddev_lint_cmd_default_checks_only():
    cmd = DdevLintTool().cmd(DdevLintInput(integration="mycheck"))
    assert cmd == ["ddev", "--no-interactive", "test", "-s", "mycheck"]


def test_ddev_lint_cmd_fmt_fixes():
    cmd = DdevLintTool().cmd(DdevLintInput(integration="mycheck", fmt=True))
    assert cmd == ["ddev", "--no-interactive", "test", "-fs", "mycheck"]


# --- ddev env show ---


def test_env_show_cmd():
    assert DdevEnvShowTool().cmd(EnvShowInput(integration="mycheck")) == [
        "ddev",
        "--no-interactive",
        "env",
        "show",
        "mycheck",
    ]


# --- ddev env start ---


@pytest.mark.parametrize(
    "dev,expected",
    [
        (False, ["ddev", "--no-interactive", "env", "start", "mycheck", "py3.11-1.23"]),
        (True, ["ddev", "--no-interactive", "env", "start", "--dev", "mycheck", "py3.11-1.23"]),
    ],
)
def test_env_start_cmd(dev, expected):
    assert DdevEnvStartTool().cmd(EnvStartInput(integration="mycheck", environment="py3.11-1.23", dev=dev)) == expected


# --- ddev env test ---


@pytest.mark.parametrize("kwargs,expected_envs", [({}, "all"), ({"environment": "py3.11-1.23"}, "py3.11-1.23")])
def test_env_test_cmd(kwargs: dict[str, str], expected_envs: str):
    cmd = DdevEnvTestTool().cmd(EnvTestInput(integration="mycheck", **kwargs))
    assert cmd == ["ddev", "--no-interactive", "env", "test", "--dev", "mycheck", "--envs", expected_envs]


# --- ddev env stop ---


def test_env_stop_cmd():
    assert DdevEnvStopTool().cmd(EnvStopInput(integration="mycheck", environment="py3.11-1.23")) == [
        "ddev",
        "--no-interactive",
        "env",
        "stop",
        "mycheck",
        "py3.11-1.23",
    ]


# --- ddev release changelog ---


@pytest.mark.parametrize("change_type", ["fixed", "added", "changed"])
def test_release_changelog_cmd_change_type(change_type: str):
    cmd = DdevReleaseChangelogTool().cmd(
        ReleaseChangelogInput(change_type=change_type, integration="mycheck", message="msg")
    )
    assert cmd[4] == change_type


def test_release_changelog_cmd_message_placement():
    cmd = DdevReleaseChangelogTool().cmd(
        ReleaseChangelogInput(change_type="fixed", integration="mycheck", message="Some message")
    )
    assert cmd[-2] == "-m"
    assert cmd[-1] == "Some message"


# --- ddev validate ---


@pytest.mark.parametrize("subcommand", ["config", "models", "metadata", "service-checks", "all"])
def test_validate_cmd_all_subcommands(subcommand: str):
    cmd = DdevValidateTool().cmd(DdevValidateInput(subcommand=subcommand, integration="mycheck"))
    assert cmd == ["ddev", "--no-interactive", "validate", subcommand, "mycheck"]


@pytest.mark.parametrize("subcommand", ["config", "models", "metadata", "service-checks"])
def test_validate_cmd_sync_flag_per_subcommand(subcommand: str):
    cmd = DdevValidateTool().cmd(DdevValidateInput(subcommand=subcommand, integration="mycheck", sync=True))
    assert cmd == ["ddev", "--no-interactive", "validate", subcommand, "--sync", "mycheck"]


def test_validate_cmd_all_uses_fix_flag():
    cmd = DdevValidateTool().cmd(DdevValidateInput(subcommand="all", integration="mycheck", sync=True))
    assert cmd == ["ddev", "--no-interactive", "validate", "all", "--fix", "mycheck"]
