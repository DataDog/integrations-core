# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING

from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.fs.file_registry import FileRegistry

from .core.protocol import ToolProtocol
from .core.types import ToolDefinition, ToolResult

if TYPE_CHECKING:
    from ddev.ai.agent.scope import AgentScope
    from ddev.ai.config.models import AgentConfig
    from ddev.ai.react.factory import ReActProcessFactory
    from ddev.ai.tools.http.response_store import ResponseStore
    from ddev.ai.tools.lab.capture_store import CaptureStore


@dataclass
class ToolContext:
    """Shared resources passed to every tool factory during construction."""

    file_registry: FileRegistry
    scope: AgentScope
    agent_config: AgentConfig
    process_factory: ReActProcessFactory
    response_store: ResponseStore
    capture_store: CaptureStore

    @property
    def policy(self) -> FileAccessPolicy:
        return self.file_registry.policy


def _plain_factory(tool_cls: type[ToolProtocol], ctx: ToolContext) -> ToolProtocol:
    return tool_cls()


def _file_registry_factory(tool_cls: type, ctx: ToolContext) -> ToolProtocol:
    return tool_cls(ctx.file_registry, ctx.scope.owner_id)


def _file_policy_factory(tool_cls: type, ctx: ToolContext) -> ToolProtocol:
    return tool_cls(ctx.policy)


def _spawn_subagent_factory(tool_cls: type, ctx: ToolContext) -> ToolProtocol:
    return tool_cls(parent_scope=ctx.scope, agent_config=ctx.agent_config, process_factory=ctx.process_factory)


def _response_store_factory(tool_cls: type, ctx: ToolContext) -> ToolProtocol:
    return tool_cls(ctx.response_store)


def _capture_store_factory(tool_cls: type, ctx: ToolContext) -> ToolProtocol:
    return tool_cls(ctx.capture_store)


@dataclass(frozen=True)
class ToolSpec:
    """Lazy pointer to a tool class and how to construct it.

    ``module`` is relative to the registry's package (e.g. ``"fs.read_file"``).
    ``factory`` receives the already-imported class and the shared ToolContext
    and returns a constructed tool instance.
    ``read_only`` marks tools that only inspect state and never mutate it.
    """

    module: str
    cls: str
    factory: Callable[[type, ToolContext], ToolProtocol] = _plain_factory
    read_only: bool = False


# Server (provider-executed) tools.
NATIVE_TOOL_READ_ONLY: dict[str, bool] = {
    "web_search": True,
    "web_fetch": True,
}
NATIVE_TOOL_NAMES: list[str] = list(NATIVE_TOOL_READ_ONLY)

TOOL_MANIFEST: dict[str, ToolSpec] = {
    "append_file": ToolSpec("fs.append_file", "AppendFileTool", factory=_file_registry_factory, read_only=False),
    "copy_path": ToolSpec("fs.copy_path", "CopyPathTool", factory=_file_policy_factory, read_only=False),
    "create_file": ToolSpec("fs.create_file", "CreateFileTool", factory=_file_registry_factory, read_only=False),
    "cwd": ToolSpec("fs.cwd", "CwdTool", read_only=True),
    "ddev_create": ToolSpec("shell.ddev.create", "DdevCreateTool", factory=_file_policy_factory, read_only=False),
    "ddev_env_show": ToolSpec("shell.ddev.env_show", "DdevEnvShowTool", read_only=True),
    "ddev_env_start": ToolSpec("shell.ddev.env_start", "DdevEnvStartTool", read_only=False),
    "ddev_env_stop": ToolSpec("shell.ddev.env_stop", "DdevEnvStopTool", read_only=False),
    "ddev_env_test": ToolSpec("shell.ddev.env_test", "DdevEnvTestTool", read_only=True),
    "ddev_lint": ToolSpec("shell.ddev.ddev_lint", "DdevLintTool", read_only=False),
    "ddev_release_changelog": ToolSpec("shell.ddev.release_changelog", "DdevReleaseChangelogTool", read_only=False),
    "ddev_test": ToolSpec("shell.ddev.ddev_test", "DdevTestTool", read_only=True),
    "ddev_validate": ToolSpec("shell.ddev.validate", "DdevValidateTool", read_only=False),
    "delete_file": ToolSpec("fs.delete_file", "DeleteFileTool", factory=_file_registry_factory, read_only=False),
    "docker": ToolSpec("shell.docker", "DockerTool", read_only=False),
    "edit_file": ToolSpec("fs.edit_file", "EditFileTool", factory=_file_registry_factory, read_only=False),
    "grep": ToolSpec("shell.grep", "GrepTool", factory=_file_policy_factory, read_only=True),
    "http_get": ToolSpec("http.http_get", "HttpGetTool", factory=_response_store_factory, read_only=True),
    # POST may mutate state; reviewers inspect saved responses with read_file/grep.
    "http_post": ToolSpec("http.http_post", "HttpPostTool", factory=_response_store_factory, read_only=False),
    "kubectl": ToolSpec("shell.kubectl", "KubectlTool", read_only=False),
    # Commands run in the lab can change its state.
    "lab_capture": ToolSpec("lab.lab_capture", "LabCaptureTool", factory=_capture_store_factory, read_only=False),
    "lab_discard": ToolSpec("lab.lab_discard", "LabDiscardTool", factory=_capture_store_factory, read_only=False),
    "list_files": ToolSpec("shell.list_files", "ListFilesTool", read_only=True),
    "mkdir": ToolSpec("fs.mkdir", "MkdirTool", factory=_file_policy_factory, read_only=False),
    "read_file": ToolSpec("fs.read_file", "ReadFileTool", factory=_file_registry_factory, read_only=True),
    "spawn_identical_subagents": ToolSpec(
        "agents.spawn_identical_subagents",
        "SpawnIdenticalSubagentsTool",
        factory=_spawn_subagent_factory,
        read_only=False,
    ),
    "spawn_subagent": ToolSpec(
        "agents.spawn_subagent",
        "SpawnSubagentTool",
        factory=_spawn_subagent_factory,
        read_only=False,
    ),
    # read_only=False because a reviewer must never be able to end the run on its own.
    "stop_flow": ToolSpec("stop_flow", "StopFlowTool", read_only=False),
}


class ToolRegistry:
    """Registry holding all available tools."""

    def __init__(self, tools: list[ToolProtocol], native_tool_names: Sequence[str] | None = None) -> None:
        self._tools: dict[str, ToolProtocol] = {tool.name: tool for tool in tools}
        self._native_tool_names: tuple[str, ...] = tuple(native_tool_names or ())

    def native_tool_names(self, allowed_tools: Sequence[str] | None = None) -> tuple[str, ...]:
        """Select registered provider-executed tools in registry order."""
        if allowed_tools is None:
            return self._native_tool_names
        allowed = set(allowed_tools)
        return tuple(name for name in self._native_tool_names if name in allowed)

    @staticmethod
    def available_tool_names() -> list[str]:
        """All names from_names can resolve, with native tools after local tools."""
        return [*TOOL_MANIFEST, *NATIVE_TOOL_NAMES]

    @classmethod
    def validate_names(cls, names: Sequence[str]) -> None:
        unknown = set(names) - set(cls.available_tool_names())
        if unknown:
            raise ValueError(f"Unknown tool names: {sorted(unknown)}")

    @classmethod
    def from_names(
        cls,
        tool_names: list[str],
        *,
        scope: AgentScope,
        file_registry: FileRegistry,
        agent_config: AgentConfig,
        process_factory: ReActProcessFactory,
        response_store: ResponseStore,
        capture_store: CaptureStore,
    ) -> ToolRegistry:
        """Build a ToolRegistry from a list of tool name strings.

        The file_registry is shared across all owners in a run so that the access
        policy applies globally; hashes inside it are partitioned by owner_id so
        each owner must still read-before-write on its own.

        ``process_factory`` is only consumed by tools that spawn child agents.
        `response_store` is only consumed by the HTTP tools, and `capture_store` by the lab tools.
        """
        ctx = ToolContext(
            file_registry=file_registry,
            scope=scope,
            agent_config=agent_config,
            process_factory=process_factory,
            response_store=response_store,
            capture_store=capture_store,
        )
        tools: list[ToolProtocol] = []
        native_tool_names: list[str] = []
        for name in tool_names:
            if name in NATIVE_TOOL_NAMES:
                native_tool_names.append(name)
                continue
            spec = TOOL_MANIFEST.get(name)
            if spec is None:
                raise ValueError(f"Unknown tool name: {name!r}")
            tool_cls = getattr(import_module(f"{__package__}.{spec.module}"), spec.cls)
            tools.append(spec.factory(tool_cls, ctx))
        return cls(tools, native_tool_names=native_tool_names)

    def definitions(self, allowed_tools: Sequence[str] | None = None) -> list[ToolDefinition]:
        """Select local tool definitions in registry order. None selects all local tools."""
        allowed = None if allowed_tools is None else set(allowed_tools)
        return [tool.definition for name, tool in self._tools.items() if allowed is None or name in allowed]

    async def run(self, name: str, raw: dict[str, object]) -> ToolResult:
        """Execute a tool by name, returning an error result if not found."""
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(success=False, error=f"Unknown tool: {name!r}")
        return await tool.run(raw)

    def get(self, name: str) -> ToolProtocol | None:
        """Look up a registered tool instance by name, or None if not registered."""
        return self._tools.get(name)


def filter_read_only(tool_names: list[str]) -> list[str]:
    """Return only the read-only names. Unknown names raise."""
    out: list[str] = []
    for name in tool_names:
        if name in NATIVE_TOOL_READ_ONLY:
            if NATIVE_TOOL_READ_ONLY[name]:
                out.append(name)
            continue
        spec = TOOL_MANIFEST.get(name)
        if spec is None:
            raise ValueError(f"Unknown tool name: {name!r}")
        if spec.read_only:
            out.append(name)
    return out
