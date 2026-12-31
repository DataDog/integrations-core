# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.shell.base import CmdTool


class DdevCreateTool(CmdTool[BaseToolInput]):
    """Scaffolds this run's integration, a new Datadog Agent check, with all boilerplate files and
    directory structure. Takes no input: the integration is the one this run was started for.
    Use before writing any integration code."""

    timeout = 60

    def __init__(self, policy: FileAccessPolicy) -> None:
        self._integration_name = policy.integration_name

    @property
    def name(self) -> str:
        return "ddev_create"

    def cmd(self, tool_input: BaseToolInput) -> list[str]:
        # --no-color keeps ANSI escape codes out of the output the agent reads.
        return [
            "ddev",
            "--no-color",
            "--no-interactive",
            "create",
            "check",
            self._integration_name,
        ]
