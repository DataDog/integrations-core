# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import BindingConfig, ModelConfig, ModelResolver, ResolvedModel, Route
from ddev.ai.runtime.connections import RunRoute

MODEL_SELECTION_NAME = "model-selection.json"
LEGACY_RESUME_WARNING = "The original models for this run are unknown. Resuming with the current model selection."


class SavedSelectionError(RunAbortError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            f"Cannot resume with the saved model selection: {detail}\n"
            "Restore access to the saved models and retry, or choose Launch to start a new run."
        )


class ModelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    requested: str
    canonical: str
    model: ModelConfig
    header_names: tuple[str, ...]
    max_tokens: int | None = Field(default=None, ge=1)

    @classmethod
    def capture(cls, requested: str, resolved: ResolvedModel, *, max_tokens: int | None = None) -> ModelSelection:
        binding = BindingConfig(protocol=resolved.binding.protocol, model=resolved.binding.model)
        return cls(
            requested=requested,
            canonical=resolved.canonical,
            model=_with_binding(resolved.model, resolved.route, binding),
            header_names=tuple(sorted({name.lower() for name in resolved.binding.headers})),
            max_tokens=max_tokens,
        )

    def restore(self, resolver: ModelResolver, route: Route) -> tuple[ModelConfig, list[str]]:
        changes = []
        try:
            canonical, _ = resolver.model_spec(self.requested)
        except ValueError:
            changes.append(f"requested model {self.requested!r} is no longer in the catalog")
        else:
            if canonical != self.canonical:
                changes.append(f"{self.requested!r} now resolves to {canonical!r}")

        current = resolver.models.get(self.canonical)
        saved_binding = self.model.bindings[route]
        headers: dict[str, str] = {}
        if current is None:
            changes.append(f"{self.canonical!r} is no longer in the catalog")
        else:
            saved_limits = self.model.model_dump(exclude={"bindings"})
            for field, value in current.model_dump(exclude={"bindings"}).items():
                if value != saved_limits[field]:
                    changes.append(f"catalog {field} changed")
            binding = current.bindings.get(route)
            if binding is None:
                changes.append(f"the catalog no longer defines a {route.value} binding")
            else:
                if binding.protocol != saved_binding.protocol:
                    changes.append(f"catalog protocol changed to {binding.protocol!r}")
                if binding.model != saved_binding.model:
                    changes.append(f"catalog wire model changed to {binding.model!r}")
                names = {name.lower() for name in binding.headers}
                if added := names - set(self.header_names):
                    changes.append(f"ignoring new catalog headers: {', '.join(sorted(added))}")
                if current.provider == self.model.provider and binding.protocol == saved_binding.protocol:
                    headers = {
                        name: value for name, value in binding.headers.items() if name.lower() in self.header_names
                    }
        if missing := set(self.header_names) - {name.lower() for name in headers}:
            changes.append(
                f"saved headers unavailable: {', '.join(sorted(missing))}. "
                "If the request fails, restore those headers in the model catalog and retry."
            )
        return _with_binding(
            self.model,
            route,
            BindingConfig(protocol=saved_binding.protocol, model=saved_binding.model, headers=headers),
        ), changes

    def describe(self, name: str) -> str:
        binding = next(iter(self.model.bindings.values()))
        limits = f"context {self.model.context_window:,}"
        if self.model.max_input_tokens is not None:
            limits += f", max input {self.model.max_input_tokens:,}"
        if self.model.max_output_tokens is not None:
            limits += f", max output {self.model.max_output_tokens:,}"
        if self.max_tokens is not None:
            limits += f", configured max_tokens {self.max_tokens:,}"
        return (
            f"{name}: {self.requested} → {self.canonical} · "
            f"{binding.model} ({self.model.provider}, {binding.protocol}) · {limits}"
        )


def _with_binding(model: ModelConfig, route: Route, binding: BindingConfig) -> ModelConfig:
    return ModelConfig.model_validate({**model.model_dump(exclude={"bindings"}), "bindings": {route: binding}})


class RunModelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1] = 1
    route: RunRoute
    agents: dict[str, ModelSelection]

    @model_validator(mode="after")
    def validate_bindings(self) -> RunModelSelection:
        for selection in self.agents.values():
            bindings = selection.model.bindings
            if bindings.keys() != {self.route.effective} or bindings[self.route.effective].headers:
                raise ValueError("A saved model must have only its effective route binding, without header values.")
        return self

    @classmethod
    def read(cls, root: Path) -> RunModelSelection | None:
        path = root / MODEL_SELECTION_NAME
        if path.is_symlink():
            raise SavedSelectionError("The selection must be a regular file, not a symbolic link.")
        try:
            contents = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError):
            raise SavedSelectionError("The selection could not be read.") from None
        try:
            return cls.model_validate_json(contents)
        except ValidationError:
            raise SavedSelectionError("The selection is invalid or uses an unsupported version.") from None

    def write(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=root, encoding="utf-8", mode="w", delete=False) as file:
            temp = Path(file.name)
            try:
                file.write(self.model_dump_json(indent=2) + "\n")
                file.close()
                temp.replace(root / MODEL_SELECTION_NAME)
            finally:
                temp.unlink(missing_ok=True)
