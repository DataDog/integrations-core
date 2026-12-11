# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from typing import Annotated, Literal

from pydantic import Field

from ddev.ai.tools.core.base import BaseToolInput
from ddev.ai.tools.shell.base import CmdTool

ValidateSubcommand = Literal["config", "models", "metadata", "service-checks", "all"]


class DdevValidateInput(BaseToolInput):
    subcommand: Annotated[
        ValidateSubcommand,
        Field(
            description=(
                "Which validator to run. Options:"
                "- 'config': validates assets/configuration/spec.yaml against data/conf.yaml.example. "
                "- 'models': validates spec.yaml against datadog_checks/<integration>/config_models/. "
                "- 'metadata': validates metadata.csv. "
                "- 'service-checks': validates the service check metadata referenced by manifest.json. "
                "- 'all': runs all ~20 validators in parallel. Some of these always scan the entire "
                "repository, so the output may include failures for files outside of <integration>. "
                "IGNORE those unrelated failures — only act on failures that reference files inside "
                "your integration's directory.  It might take a long time to run. Use 'all' only as "
                "a final sweep to catch issues the targeted validators do not cover."
            )
        ),
    ]
    integration: Annotated[str, Field(description="Integration name to validate")]
    sync: Annotated[
        bool,
        Field(
            description=(
                "Regenerate / auto-fix derived files instead of only checking. "
                "For 'config', regenerates conf.yaml.example. "
                "For 'models', regenerates config_models/. "
                "For 'metadata', rewrites metadata.csv into canonical form. "
                "For 'service-checks', syncs the integration display name in service_checks.json. "
                "For 'all', auto-fixes every validator that supports it."
            )
        ),
    ] = False


class DdevValidateTool(CmdTool[DdevValidateInput]):
    """Validates configuration, metric metadata, or service check metadata.
    Set `sync=true` to regenerate or fix files supported by the selected validator."""

    timeout = 660

    @property
    def name(self) -> str:
        return "ddev_validate"

    def cmd(self, tool_input: DdevValidateInput) -> list[str]:
        cmd = ["ddev", "--no-interactive", "validate", tool_input.subcommand]
        if tool_input.sync:
            cmd.append("--fix" if tool_input.subcommand == "all" else "--sync")
        cmd.append(tool_input.integration)
        return cmd
