# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import BindingConfig, ModelConfig, ModelResolver, PricingConfig, ResolvedModel, Route

MANIFEST_NAME = "manifest.json"
RECOVERY_HELP = (
    "Restore access to the saved selection and retry, or choose Launch to start a new run with different settings."
)
LEGACY_RESUME_WARNING = (
    "This run has no recorded model selection. Resuming will resolve and record the current settings."
)


class LegacyResumeConfirmationRequired(RunAbortError):
    """No observer confirmed a legacy run's new model selection."""


class LegacyResumeCancelled(RunAbortError):
    """The user chose not to resume without the original selection."""


class SavedSelectionError(RunAbortError):
    """The saved selection cannot be read or used without substituting a model or route."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"Cannot resume with the saved model selection: {detail}\n{RECOVERY_HELP}")


@dataclass(frozen=True)
class RunRoute:
    requested: Route
    effective: Route
    fallback_reason: str | None = None

    def describe(self) -> str:
        description = f"Requested route: {self.requested}; effective route: {self.effective}."
        if self.fallback_reason:
            return f"{description} {self.fallback_reason} AI Gateway access was not checked."
        return description


class ModelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    requested_model: str
    canonical_model: str
    provider: str
    protocol: str
    wire_model: str
    context_window: int = Field(gt=0)
    max_input_tokens: int | None = Field(gt=0)
    max_output_tokens: int | None = Field(gt=0)
    max_tokens: int = Field(gt=0)
    reasoning_effort: str | None
    pricing: PricingConfig | None
    header_names: tuple[str, ...]

    @classmethod
    def capture(cls, model: ResolvedModel, *, requested: str, max_tokens: int, effort: str | None) -> ModelSelection:
        return cls(
            requested_model=requested,
            canonical_model=model.canonical,
            provider=model.model.provider,
            protocol=model.binding.protocol,
            wire_model=model.binding.model,
            context_window=model.model.context_window,
            max_input_tokens=model.model.max_input_tokens,
            max_output_tokens=model.model.max_output_tokens,
            max_tokens=max_tokens,
            reasoning_effort=effort,
            pricing=model.model.pricing,
            header_names=tuple(sorted({name.lower() for name in model.binding.headers})),
        )

    def config_fields(self) -> dict[str, str | int | None]:
        return {
            "provider": self.provider,
            "model": self.requested_model,
            "max_tokens": self.max_tokens,
            "reasoning_effort": self.reasoning_effort,
        }

    def restore(self, route: Route, resolver: ModelResolver) -> ResolvedModel:
        headers: dict[str, str] = {}
        if self.header_names:
            current = resolver.models.get(self.canonical_model)
            if current is None:
                raise ValueError(
                    f"The saved model {self.canonical_model!r} is missing from the catalog. "
                    "Restore that catalog entry to recover its required headers."
                )
            binding = current.bindings.get(route) if current.provider == self.provider else None
            header_names = set(self.header_names)
            if binding is not None and binding.protocol == self.protocol and binding.model == self.wire_model:
                headers = {name: value for name, value in binding.headers.items() if name.lower() in header_names}
            missing = header_names - {name.lower() for name in headers}
            if missing:
                raise ValueError(f"The saved binding is missing catalog headers: {', '.join(sorted(missing))}.")

        binding = BindingConfig(protocol=self.protocol, model=self.wire_model, headers=headers)
        spec = ModelConfig(
            provider=self.provider,
            context_window=self.context_window,
            max_input_tokens=self.max_input_tokens,
            max_output_tokens=self.max_output_tokens,
            pricing=self.pricing,
            bindings={route: binding},
        )
        return ResolvedModel(canonical=self.canonical_model, route=route, model=spec, binding=binding)

    def describe(self, name: str) -> str:
        limits = f"context {self.context_window:,}, output budget {self.max_tokens:,}"
        if self.max_input_tokens is not None:
            limits += f", max input {self.max_input_tokens:,}"
        if self.max_output_tokens is not None:
            limits += f", max output {self.max_output_tokens:,}"
        if self.reasoning_effort is not None:
            limits += f", effort {self.reasoning_effort}"
        return (
            f"{name}: {self.requested_model} → {self.canonical_model} · "
            f"{self.wire_model} ({self.provider}, {self.protocol}) · {limits}"
        )


class RunManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    route: RunRoute
    catalog_revision: str
    agents: dict[str, ModelSelection]

    @classmethod
    def read(cls, root: Path) -> RunManifest | None:
        path = root / MANIFEST_NAME
        if path.is_symlink():
            raise SavedSelectionError("The manifest must be a regular file, not a symbolic link.")
        try:
            contents = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError):
            raise SavedSelectionError("The manifest could not be read.") from None
        try:
            return cls.model_validate_json(contents)
        except ValidationError:
            raise SavedSelectionError("The manifest is invalid or uses an unsupported version.") from None

    def write(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=root, encoding="utf-8", mode="w", delete=False) as file:
            temp = Path(file.name)
            try:
                file.write(self.model_dump_json(indent=2) + "\n")
                file.close()
                temp.replace(root / MANIFEST_NAME)
            finally:
                temp.unlink(missing_ok=True)
