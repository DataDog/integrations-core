# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Load and validate versioned JSON flow input documents."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from os import PathLike, fspath
from pathlib import Path
from typing import Any, Protocol, assert_never

from ddev.ai.config.errors import ConfigError
from ddev.ai.config.models import (
    FlowInput,
    FlowInputField,
    InputConversionError,
    InputType,
    ResolvedFlow,
    RuntimeVariables,
    ScalarInputType,
)

FLOW_INPUTS_SCHEMA_VERSION = 1
ENVELOPE_KEYS = frozenset({"version", "flow", "inputs"})


class FlowLookup(Protocol):
    """Resolve a declared flow name to its validated definition."""

    def get_flow(self, name: str) -> ResolvedFlow: ...


class FlowInputError(ConfigError):
    """Raised when a flow input document or any of its values is invalid.

    Error messages identify the offending field path (such as
    ``inputs.endpoints[1].url``) without echoing raw input values.
    """

    def __init__(self, detail: str, *, field: str | None = None) -> None:
        self.field = field
        self.detail = detail
        message = f"{field}: {detail}" if field else detail
        super().__init__(message)


@dataclass(frozen=True)
class LoadedFlowInputs:
    """Validated flow and converted runtime values loaded from a JSON file."""

    version: int
    flow: ResolvedFlow
    values: RuntimeVariables
    source: Path


@dataclass(frozen=True)
class JsonNumberToken:
    """Preserve exact JSON decimal or exponent literal text before model conversion."""

    raw: str


class JsonObject(dict[str, Any]):
    """Dictionary built by ``json.loads`` that records duplicate object keys."""

    def __init__(self, pairs: list[tuple[str, Any]]) -> None:
        super().__init__()
        self.duplicate_keys: list[str] = []
        for key, value in pairs:
            if key in self and key not in self.duplicate_keys:
                self.duplicate_keys.append(key)
            self[key] = value


def normalize_text_value(value: str) -> str | None:
    """Trim surrounding whitespace and treat blank text as absent."""
    return value.strip() or None


def default_boolean_value(default: object | None) -> bool:
    """Normalize a declared boolean default for form controls."""
    return default if isinstance(default, bool) else str(default).lower() == "true"


def default_for_object_field(object_default: object | None, field: FlowInputField) -> object | None:
    """Resolve the effective default for a field within an object input."""
    parent_values = object_default if isinstance(object_default, Mapping) else {}
    parent_default = parent_values.get(field.name)
    return field.default if parent_default is None else parent_default


def default_for_multi_item(flow_input: FlowInput, index: int) -> object | None:
    """Resolve the declared default for one item in a multi input."""
    defaults = flow_input.default if isinstance(flow_input.default, list) else []
    return defaults[index] if index < len(defaults) else None


def load_flow_inputs(path: str | PathLike[str], flow_lookup: FlowLookup) -> LoadedFlowInputs:
    """Read a versioned JSON inputs file, resolve its flow, and convert inputs once."""
    try:
        raw_path = fspath(path)
    except TypeError:
        raise FlowInputError("input path is not valid") from None
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        raise FlowInputError("input path is not valid")

    supplied = Path(raw_path)
    try:
        # Validate native component lookup before resolving: Python 3.13.0's
        # resolve(strict=True) can collapse `file/..` without raising NotADirectoryError.
        supplied.stat()
        source = supplied.resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        raise FlowInputError("input file does not exist") from None
    except (OSError, ValueError):
        raise FlowInputError("input path is not valid") from None

    raw_document = _read_json_document(source)

    version, flow_name, raw_inputs = _parse_envelope(raw_document)
    flow = _lookup_flow(flow_lookup, flow_name)
    values = prepare_flow_inputs(flow, raw_inputs, base_dir=source.parent)
    return LoadedFlowInputs(version=version, flow=flow, values=values, source=source)


def prepare_flow_inputs(
    flow: ResolvedFlow,
    raw_inputs: Mapping[str, object],
    *,
    base_dir: Path | None = None,
) -> RuntimeVariables:
    """Validate structured input values against a resolved flow and convert them once.

    Relative paths supplied in ``raw_inputs`` are resolved against ``base_dir`` when
    provided. Flow-declared defaults keep their declared values.
    """
    declared = {flow_input.name: flow_input for flow_input in flow.inputs}
    unknown = sorted(set(raw_inputs) - set(declared))
    if unknown:
        raise FlowInputError("undeclared input", field=f"inputs.{unknown[0]}")

    prepared: dict[str, object] = {}
    for flow_input in flow.inputs:
        field_path = f"inputs.{flow_input.name}"
        if flow_input.name not in raw_inputs:
            normalized = _prepare_omitted_input(flow_input, field_path)
        else:
            normalized = _prepare_input_value(flow_input, raw_inputs[flow_input.name], field_path, base_dir=base_dir)
        if normalized is not None:
            prepared[flow_input.name] = normalized

    try:
        return flow.convert_inputs(prepared)
    except InputConversionError as error:
        raise FlowInputError(error.detail, field=f"inputs.{error.error_path}") from None
    except ValueError:
        raise FlowInputError("invalid input value", field="inputs") from None


def _lookup_flow(flow_lookup: FlowLookup, flow_name: str) -> ResolvedFlow:
    try:
        return flow_lookup.get_flow(flow_name)
    except ConfigError:
        flows = getattr(flow_lookup, "flows", None)
        if isinstance(flows, Mapping) and flow_name in flows:
            raise FlowInputError("flow configuration is invalid", field="flow") from None
        raise FlowInputError("unknown flow", field="flow") from None


def _read_json_document(path: Path) -> object:
    try:
        exists = path.exists()
        is_file = path.is_file() if exists else False
    except (OSError, ValueError):
        raise FlowInputError("input path is not valid") from None
    if not exists:
        raise FlowInputError("input file does not exist")
    if not is_file:
        raise FlowInputError("input path is not a file")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise FlowInputError("input file is not valid UTF-8") from None
    except OSError:
        raise FlowInputError("input file could not be read") from None

    try:
        raw = json.loads(
            text,
            object_pairs_hook=JsonObject,
            parse_float=JsonNumberToken,
            parse_constant=_reject_json_constant,
        )
        _check_duplicate_keys(raw, path="")
    except json.JSONDecodeError as error:
        raise FlowInputError(f"invalid JSON at line {error.lineno}, column {error.colno}: {error.msg}") from None
    except RecursionError:
        raise FlowInputError("JSON exceeds the supported nesting depth") from None
    except ValueError:
        raise FlowInputError("invalid JSON numeric value") from None

    return raw


def _reject_json_constant(_token: str) -> Any:
    raise FlowInputError("invalid JSON constant (NaN and Infinity are not supported)")


def _check_duplicate_keys(value: object, *, path: str) -> None:
    if isinstance(value, JsonObject):
        if value.duplicate_keys:
            raise FlowInputError("duplicate key", field=_join_field(path, value.duplicate_keys[0]))
        for key, item in value.items():
            _check_duplicate_keys(item, path=_join_field(path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_duplicate_keys(item, path=f"{path}[{index}]")


def _join_field(prefix: str, key: str) -> str:
    return f"{prefix}.{key}" if prefix else key


def _parse_envelope(raw: object) -> tuple[int, str, Mapping[str, object]]:
    if not isinstance(raw, Mapping):
        raise FlowInputError("top-level JSON value must be an object")

    unknown = sorted(set(raw) - ENVELOPE_KEYS)
    if unknown:
        raise FlowInputError("undeclared key", field=unknown[0])

    if "version" not in raw:
        raise FlowInputError("required field is missing", field="version")
    version = raw["version"]
    if not isinstance(version, int) or isinstance(version, bool):
        raise FlowInputError("must be an integer", field="version")
    if version != FLOW_INPUTS_SCHEMA_VERSION:
        raise FlowInputError(
            f"unsupported schema version (expected {FLOW_INPUTS_SCHEMA_VERSION})",
            field="version",
        )

    if "flow" not in raw:
        raise FlowInputError("required field is missing", field="flow")
    flow_name = raw["flow"]
    if not isinstance(flow_name, str):
        raise FlowInputError("must be a string", field="flow")
    _validate_utf8_text(flow_name, field_path="flow")
    if not flow_name.strip():
        raise FlowInputError("must be a non-empty string", field="flow")

    if "inputs" not in raw:
        raise FlowInputError("required field is missing", field="inputs")
    raw_inputs = raw["inputs"]
    if not isinstance(raw_inputs, Mapping):
        raise FlowInputError("must be an object", field="inputs")

    return version, flow_name, raw_inputs


def _prepare_omitted_input(flow_input: FlowInput, field_path: str) -> object | None:
    if flow_input.multi:
        if flow_input.default is None:
            if flow_input.required:
                raise FlowInputError("required input is missing", field=field_path)
            return None
        if not isinstance(flow_input.default, list):
            return None
        if flow_input.input_type is InputType.OBJECT:
            return [
                _prepare_default_object(flow_input.fields, item, f"{field_path}[{index}]")
                for index, item in enumerate(flow_input.default)
            ]
        items: list[object] = []
        for index, item in enumerate(flow_input.default):
            item_path = f"{field_path}[{index}]"
            value = _untouched_scalar_value(flow_input.input_type, item)
            if value is None:
                raise FlowInputError("item cannot be empty", field=item_path)
            items.append(value)
        return items

    if flow_input.input_type is InputType.OBJECT:
        if flow_input.default is not None:
            return _prepare_default_object(flow_input.fields, flow_input.default, field_path)
        if flow_input.required:
            raise FlowInputError("required input is missing", field=field_path)
        return _prepare_default_object(flow_input.fields, None, field_path)

    if flow_input.default is not None:
        value = _untouched_scalar_value(flow_input.input_type, flow_input.default)
        if value is None:
            if flow_input.required:
                raise FlowInputError("required value cannot be empty", field=field_path)
            return None
        return value

    if flow_input.required:
        raise FlowInputError("required input is missing", field=field_path)
    if flow_input.input_type is InputType.BOOLEAN:
        return default_boolean_value(None)
    return None


def _untouched_scalar_value(input_type: ScalarInputType, default: object | None) -> object | None:
    """Return the normalized value an untouched scalar editor produces for a default."""
    match input_type:
        case InputType.BOOLEAN:
            return default_boolean_value(default)
        case InputType.STRING | InputType.PATH:
            if default is None:
                return None
            return normalize_text_value(str(default))
        case InputType.NUMBER:
            return normalize_text_value(default) if isinstance(default, str) else default
        case unexpected:
            assert_never(unexpected)


def _finalize_object_fields(
    fields: list[FlowInputField],
    field_values: Mapping[str, object | None],
    field_path: str,
    *,
    omit_when_empty: bool,
    missing_reasons: Mapping[str, str] | None = None,
) -> dict[str, object] | None:
    if (
        omit_when_empty
        and all(value is None for value in field_values.values())
        and not any(child.required and child.input_type is InputType.BOOLEAN for child in fields)
    ):
        return None

    prepared: dict[str, object] = {}
    for child in fields:
        value = field_values[child.name]
        if value is None:
            if child.required:
                reason = (missing_reasons or {}).get(child.name, "required field is missing")
                raise FlowInputError(reason, field=f"{field_path}.{child.name}")
            continue
        prepared[child.name] = value
    return prepared


def _prepare_default_object(
    fields: list[FlowInputField],
    object_default: object | None,
    field_path: str,
) -> dict[str, object] | None:
    field_values = {
        child.name: _untouched_scalar_value(child.input_type, default_for_object_field(object_default, child))
        for child in fields
    }
    return _finalize_object_fields(fields, field_values, field_path, omit_when_empty=object_default is None)


def _prepare_input_value(
    flow_input: FlowInput,
    raw_value: object,
    field_path: str,
    *,
    base_dir: Path | None,
) -> object | None:
    if raw_value is None:
        if flow_input.required:
            raise FlowInputError("required input cannot be null", field=field_path)
        return _prepare_omitted_input(flow_input, field_path)

    if flow_input.multi:
        if not isinstance(raw_value, list):
            raise FlowInputError("must be a list", field=field_path)
        if not raw_value:
            if flow_input.required:
                raise FlowInputError("required input must contain at least one item", field=field_path)
            return []
        items: list[object] = []
        for index, item in enumerate(raw_value):
            item_path = f"{field_path}[{index}]"
            if item is None:
                raise FlowInputError("item cannot be null", field=item_path)
            if flow_input.input_type is InputType.OBJECT:
                item_default = default_for_multi_item(flow_input, index)
                normalized_row = _prepare_object_value(
                    flow_input.fields,
                    item,
                    item_path,
                    object_default=item_default,
                    base_dir=base_dir,
                )
                if not normalized_row and not flow_input.required and item_default is None:
                    raise FlowInputError("item cannot be empty", field=item_path)
                items.append(normalized_row)
            else:
                normalized_item = _prepare_scalar_value(
                    flow_input.input_type,
                    item,
                    item_path,
                    required=True,
                    as_content=flow_input.as_content,
                    base_dir=base_dir,
                )
                items.append(normalized_item)
        return items

    if flow_input.input_type is InputType.OBJECT:
        return _prepare_object_value(
            flow_input.fields,
            raw_value,
            field_path,
            object_default=flow_input.default,
            omit_when_empty=not flow_input.required and flow_input.default is None,
            base_dir=base_dir,
        )

    return _prepare_scalar_value(
        flow_input.input_type,
        raw_value,
        field_path,
        required=flow_input.required,
        as_content=flow_input.as_content,
        base_dir=base_dir,
    )


def _prepare_object_value(
    fields: list[FlowInputField],
    raw_value: object,
    field_path: str,
    *,
    object_default: object | None,
    omit_when_empty: bool = False,
    base_dir: Path | None,
) -> dict[str, object] | None:
    if not isinstance(raw_value, Mapping):
        raise FlowInputError("must be an object", field=field_path)

    declared = {field.name: field for field in fields}
    unknown = sorted(set(raw_value) - set(declared))
    if unknown:
        raise FlowInputError("undeclared field", field=f"{field_path}.{unknown[0]}")

    field_values: dict[str, object | None] = {}
    missing_reasons: dict[str, str] = {}
    for child in fields:
        child_path = f"{field_path}.{child.name}"
        if child.name not in raw_value:
            effective_default = default_for_object_field(object_default, child)
            field_values[child.name] = (
                _untouched_scalar_value(child.input_type, effective_default)
                if effective_default is not None or (not child.required and child.input_type is InputType.BOOLEAN)
                else None
            )
            missing_reasons[child.name] = "required field is missing"
            continue

        raw_child = raw_value[child.name]
        if raw_child is None:
            field_values[child.name] = (
                default_boolean_value(child.default)
                if not child.required and child.input_type is InputType.BOOLEAN
                else None
            )
            missing_reasons[child.name] = "required field cannot be null"
            continue

        field_values[child.name] = _prepare_scalar_value(
            child.input_type,
            raw_child,
            child_path,
            required=False,
            as_content=child.as_content,
            base_dir=base_dir,
        )
        missing_reasons[child.name] = "required value cannot be empty"

    return _finalize_object_fields(
        fields,
        field_values,
        field_path,
        omit_when_empty=omit_when_empty,
        missing_reasons=missing_reasons,
    )


def _validate_utf8_text(value: str, *, field_path: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise FlowInputError("must contain valid Unicode characters", field=field_path) from None


def _prepare_scalar_value(
    input_type: ScalarInputType,
    raw_value: object,
    field_path: str,
    *,
    required: bool,
    as_content: bool,
    base_dir: Path | None,
) -> object | None:
    match input_type:
        case InputType.STRING:
            if not isinstance(raw_value, str):
                raise FlowInputError("must be a string", field=field_path)
            _validate_utf8_text(raw_value, field_path=field_path)
            normalized = normalize_text_value(raw_value)
            if normalized is None and required:
                raise FlowInputError("required value cannot be empty", field=field_path)
            return normalized
        case InputType.PATH:
            if not isinstance(raw_value, str):
                raise FlowInputError("must be a path string", field=field_path)
            _validate_utf8_text(raw_value, field_path=field_path)
            if "\x00" in raw_value:
                raise FlowInputError("must be a valid path", field=field_path)
            normalized = normalize_text_value(raw_value)
            if normalized is None:
                if required:
                    raise FlowInputError("required value cannot be empty", field=field_path)
                return None
            return _resolve_input_path(normalized, field_path=field_path, base_dir=base_dir, as_content=as_content)
        case InputType.NUMBER:
            if isinstance(raw_value, JsonNumberToken):
                return raw_value.raw
            if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
                raise FlowInputError("must be a number", field=field_path)
            if isinstance(raw_value, float) and not math.isfinite(raw_value):
                raise FlowInputError("must be a finite number", field=field_path)
            return raw_value
        case InputType.BOOLEAN:
            if not isinstance(raw_value, bool):
                raise FlowInputError("must be a boolean", field=field_path)
            return raw_value
        case unexpected:
            assert_never(unexpected)


def _resolve_input_path(raw_path: str, *, field_path: str, base_dir: Path | None, as_content: bool) -> str:
    try:
        candidate = Path(raw_path)
        if base_dir is None or candidate.is_absolute():
            return raw_path
        joined = base_dir / candidate
        return str(joined) if as_content else str(joined.resolve())
    except (OSError, ValueError):
        raise FlowInputError("must be a valid path", field=field_path) from None
