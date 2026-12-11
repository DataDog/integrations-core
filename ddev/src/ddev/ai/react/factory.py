# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from pathlib import Path

from ddev.ai.agent.build import AgentRuntimeBuilder
from ddev.ai.agent.scope import AgentScope
from ddev.ai.config.models import AgentConfig
from ddev.ai.react.integration_tree import integration_folder_context
from ddev.ai.react.process import ReActProcess
from ddev.ai.run_events import RunEvents
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy


class ReActProcessFactory:
    """Turns (scope, agent_config, system_prompt) into a scoped, runnable ReActProcess.

    Binds the run's events, runtime builder, and task context so every caller
    creates processes the same way. Passes itself into the runtime builder so a
    `spawn_subagent` tool nested in the built runtime can launch children.
    """

    def __init__(self, runtime_builder: AgentRuntimeBuilder, events: RunEvents, *, policy: FileAccessPolicy) -> None:
        self._runtime_builder = runtime_builder
        self._events = events
        self._policy = policy
        self._working_directory_context = (
            "## Working directory and repository\n\n"
            f"- Process working directory: `{Path.cwd()}`\n"
            f"- Repository root this flow writes to: `{policy.write_root}`\n\n"
            "Relative paths passed to tools resolve against the process working directory. "
            "Use the repository root to form absolute paths to files in the repository."
        )

    def _task_context(self) -> str:
        """The prefix for a task prompt; the integration folder is read from disk each time it is called."""
        integration_context = integration_folder_context(self._policy.integration_root)
        return f"{self._working_directory_context}\n\n{integration_context}"

    def create(self, *, scope: AgentScope, agent_config: AgentConfig, system_prompt: str) -> ReActProcess:
        runtime = self._runtime_builder(
            agent_config=agent_config,
            system_prompt=system_prompt,
            process_factory=self,
            scope=scope,
        )
        return ReActProcess(runtime, events=self._events, scope=scope, task_context=self._task_context)
