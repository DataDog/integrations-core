# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ddev.ai.config.classify import classify
from ddev.ai.config.errors import ConfigError, ErrorKind, FlowError
from ddev.ai.config.loading.discovery import discover
from ddev.ai.config.loading.files import FileError, MarkdownFile
from ddev.ai.config.models import ConfigStatus, FlowResult
from ddev.ai.config.registry import ResourceKind, ResourceRegistry
from ddev.ai.config.resolving.resolver import FlowResolver

if TYPE_CHECKING:
    from ddev.ai.agent.registry import AgentProviderRegistry
    from ddev.ai.config.models import ResolvedFlow
    from ddev.ai.config.registry import Entry, ResourceConflict
    from ddev.ai.phases.registry import PhaseRegistryProtocol
    from ddev.ai.runtime.manifest import RunManifest


class ConfigurationEngine:
    """Thin composition root: wires discovery -> classify -> registry -> resolver.

    Owns the eager pass that validates every discovered flow at construction so callers
    can list all flows and mark the unusable ones. Does not parse, classify, or validate
    directly.
    """

    def __init__(
        self,
        core_dir: Path,
        user_dirs: list[str | Path],
        phase_registry: PhaseRegistryProtocol,
        *,
        provider_registry: AgentProviderRegistry,
        logger: logging.Logger | None = None,
    ) -> None:
        self._logger = logger or logging.getLogger(__name__)

        if not core_dir.is_dir():
            raise ConfigError(f"Core config directory does not exist or is not a directory: {core_dir}")
        resolved_dirs = [core_dir, *self._resolve_user_dirs(user_dirs)]

        entries: list[Entry[Any]] = []
        self._provider_registry = provider_registry
        self._phase_registry = phase_registry
        self._agent_files: dict[Path, MarkdownFile] = {}
        self._file_errors: dict[Path, str] = {}
        for loaded in discover(resolved_dirs):
            if isinstance(loaded, FileError):
                self._record_file_error(loaded.path, loaded.message)
                continue
            output = classify(loaded, provider_registry=provider_registry)
            entries.extend(output.entries)
            if isinstance(loaded, MarkdownFile) and any(e.kind == ResourceKind.AGENT for e in output.entries):
                self._agent_files[loaded.path] = loaded
            for file_error in output.file_errors:
                self._record_file_error(file_error.path, file_error.message)

        self._entries = entries
        self._registry = ResourceRegistry(entries)
        resolver = FlowResolver(self._registry, phase_registry)
        self._flow_results = {name: resolver.resolve(name) for name in self._registry.flow_names}
        self._add_flow_conflict_results()

    def _resolve_user_dirs(self, user_dirs: list[str | Path]) -> list[Path]:
        resolved = []
        for d in user_dirs:
            p = Path(d).expanduser().resolve()
            if not p.is_dir():
                raise ConfigError(f"User config directory does not exist or is not a directory: {p}")
            resolved.append(p)
        return resolved

    def _add_flow_conflict_results(self) -> None:
        """Surface flow-kind conflicts (disabled in the registry) as broken flows."""
        for conflict in self._registry.conflicts:
            if conflict.kind != ResourceKind.FLOW or conflict.name in self._flow_results:
                continue
            sources = ", ".join(str(s) for s in conflict.sources)
            self._flow_results[conflict.name] = FlowResult(
                conflict.name,
                ConfigStatus.BROKEN,
                [
                    FlowError(
                        ErrorKind.FLOW,
                        f"Flow {conflict.name!r} has conflicting definitions: {sources}",
                        subject=conflict.name,
                        sources=list(conflict.sources),
                    )
                ],
            )

    def _record_file_error(self, path: Path, message: str) -> None:
        existing = self._file_errors.get(path)
        self._file_errors[path] = f"{existing}; {message}" if existing else message
        self._logger.warning("Skipping unparseable config in %s: %s", path, message)

    def _file_errors_note(self) -> str:
        if not self._file_errors:
            return ""
        listed = "\n".join(f"  {p}: {msg}" for p, msg in self._file_errors.items())
        return f"\nNote: these files failed to parse and may contain the missing resource:\n{listed}"

    def get_flow(self, name: str) -> ResolvedFlow:
        result = self._flow_results.get(name)
        if result is None:
            raise ConfigError(f"Flow {name!r} not found{self._file_errors_note()}")
        if result.status is ConfigStatus.BROKEN:
            raise ConfigError(f"Flow {name!r} is invalid:\n" + "\n".join(f"  {e.message}" for e in result.errors))
        if result.resolved is None:
            raise ConfigError(f"Flow {name!r} passed validation but produced no resolved flow (engine bug)")
        return result.resolved

    def resolve_for_resume(self, name: str, manifest: RunManifest) -> ResolvedFlow | None:
        """Apply saved model fields if current model validation prevents opening a flow."""
        entries: list[Entry[Any]] = []
        for entry in self._entries:
            if entry.kind == ResourceKind.AGENT and (selection := manifest.agents.get(entry.name)) is not None:
                output = classify(
                    self._agent_files[entry.source_file],
                    provider_registry=self._provider_registry,
                    saved_model_fields=selection.config_fields(),
                )
                entries.extend(output.entries)
            else:
                entries.append(entry)
        resolver = FlowResolver(ResourceRegistry(entries), self._phase_registry)
        return resolver.resolve(name).resolved

    @property
    def flows(self) -> dict[str, FlowResult]:
        return dict(self._flow_results)

    @property
    def file_errors(self) -> dict[Path, str]:
        return dict(self._file_errors)

    @property
    def has_conflicts(self) -> bool:
        return self._registry.has_conflicts

    @property
    def conflicts(self) -> list[ResourceConflict]:
        return self._registry.conflicts
