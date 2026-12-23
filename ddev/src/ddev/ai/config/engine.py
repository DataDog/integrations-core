# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ddev.ai.agent.registry import build_agent_provider_registry
from ddev.ai.config.classify import classify
from ddev.ai.config.errors import ConfigError, ErrorKind, FlowError
from ddev.ai.config.loading.discovery import discover
from ddev.ai.config.loading.files import FileError, MarkdownFile
from ddev.ai.config.models import ConfigStatus, FlowResult
from ddev.ai.config.registry import ResourceKind, ResourceRegistry, ValidEntry
from ddev.ai.config.resolving.resolver import FlowResolver
from ddev.ai.runtime.model_selection import RunModelSelection, SavedSelectionError

if TYPE_CHECKING:
    from ddev.ai.agent.registry import AgentProviderConfig, AgentProviderRegistry
    from ddev.ai.config.models import ResolvedFlow
    from ddev.ai.config.registry import Entry, ResourceConflict
    from ddev.ai.model_catalog import ModelConfig
    from ddev.ai.phases.registry import PhaseRegistryProtocol


@dataclass(frozen=True)
class ResumeConfiguration:
    flow: ResolvedFlow
    registry: AgentProviderRegistry
    selection: RunModelSelection | None
    warnings: tuple[str, ...] = ()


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

    def resolve_resume(self, name: str, selection_file: Path, config: AgentProviderConfig) -> ResumeConfiguration:
        """Load the saved selection before validating the flow against its run-local catalog."""
        saved = RunModelSelection.read(selection_file)
        if saved is None:
            return ResumeConfiguration(self.get_flow(name), self._provider_registry, None)

        current = self._provider_registry.model_resolver
        route = saved.route.effective
        models: dict[str, ModelConfig] = {}
        warnings = []
        if self._provider_registry.requested_route != saved.route.requested:
            warnings.append(f"The configured route changed; continuing on saved route {route.value}.")
        for agent, selection in saved.agents.items():
            models[selection.canonical], changes = selection.restore(current, route)
            entry = self._registry.entry(ResourceKind.AGENT, agent)
            if isinstance(entry, ValidEntry):
                if entry.config.model != selection.requested or entry.config.provider != selection.model.provider:
                    changes.insert(0, "the flow's requested model or provider changed")
                if entry.config.max_tokens != selection.max_tokens:
                    changes.append("the flow's max_tokens changed")
            elif entry is not None:
                if self._agent_files[entry.source_file].meta.get("model") != selection.requested:
                    changes.insert(0, "the flow's requested model is no longer valid")
            if changes:
                warnings.append(f"{agent}: using saved model {selection.canonical!r}; " + "; ".join(changes))

        try:
            registry = build_agent_provider_registry(config, resolver=current.with_models(models), route=route)
        except ValueError:
            raise SavedSelectionError("The saved catalog entries are invalid or no longer supported.") from None
        entries: list[Entry[Any]] = []
        for entry in self._entries:
            if entry.kind != ResourceKind.AGENT:
                entries.append(entry)
                continue
            source = self._agent_files[entry.source_file]
            if (selected := saved.agents.get(entry.name)) is not None:
                source = replace(
                    source,
                    meta={
                        **source.meta,
                        "provider": selected.model.provider,
                        "model": selected.canonical,
                        "max_tokens": selected.max_tokens,
                    },
                )
            entries.extend(classify(source, provider_registry=registry).entries)
        result = FlowResolver(ResourceRegistry(entries), self._phase_registry).resolve(name)
        if result.resolved is None:
            raise SavedSelectionError("\n".join(error.message for error in result.errors))
        for agent in result.resolved.agents:
            if agent not in saved.agents:
                warnings.append(f"{agent}: no saved model selection; using and saving the current selection.")
        return ResumeConfiguration(result.resolved, registry, saved, tuple(warnings))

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
