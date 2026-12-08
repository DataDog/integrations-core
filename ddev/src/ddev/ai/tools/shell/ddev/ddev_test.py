# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import shlex
from typing import Annotated

from pydantic import Field

from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.shell.base import CmdTool


class DdevTestInput(BaseToolInput):
    integration: Annotated[str, Field(description="Integration name to test")]
    pytest_args: Annotated[
        list[str] | None,
        Field(description='Extra pytest arguments (e.g. ["-k", "not integration and not e2e"])'),
    ] = None


class DdevTestTool(CmdTool[DdevTestInput]):
    """Runs unit and integration tests for the given integration. Use `pytest_args`
    to pass extra pytest arguments (e.g. `["-k", "test_my_func"]`) to run specific
    tests instead of the full suite."""

    timeout = 1200

    @property
    def name(self) -> str:
        return "ddev_test"

    def cmd(self, tool_input: DdevTestInput) -> list[str]:
        cmd = ["ddev", "--no-interactive", "test", tool_input.integration]
        if tool_input.pytest_args:
            cmd += ["--pytest-args", shlex.join(tool_input.pytest_args)]
        return cmd
