# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import json
import os
import subprocess
import sys
import traceback
from pathlib import Path

import pytest

from ddev.ai.config.engine import ConfigurationEngine
from ddev.ai.config.errors import ConfigError
from ddev.ai.config.inputs import (
    FLOW_INPUTS_SCHEMA_VERSION,
    FlowInputError,
    load_flow_inputs,
    prepare_flow_inputs,
)
from ddev.ai.config.models import FlowInput, InputType, ResolvedFlow
from ddev.ai.constants import CORE_FLOWS_DIR, CORE_PHASES_DIR, CORE_PHASES_PACKAGE
from ddev.ai.phases.registry import PhaseRegistry

from .utils import make_provider_registry, write


def build_core_engine(*, user_dirs: list[Path] | None = None) -> ConfigurationEngine:
    phase_registry = PhaseRegistry()
    phase_registry.register_from(CORE_PHASES_DIR, CORE_PHASES_PACKAGE)
    return ConfigurationEngine(
        core_dir=CORE_FLOWS_DIR,
        user_dirs=user_dirs or [],
        phase_registry=phase_registry,
        provider_registry=make_provider_registry("anthropic"),
    )


class DictFlowLookup:
    def __init__(self, flows: dict[str, ResolvedFlow]) -> None:
        self._flows = flows

    def get_flow(self, name: str) -> ResolvedFlow:
        flow = self._flows.get(name)
        if flow is None:
            raise ConfigError(f"Flow {name!r} not found")
        return flow


def resolved_with_inputs(name: str, *inputs: FlowInput) -> ResolvedFlow:
    return ResolvedFlow(
        name=name,
        description=None,
        inputs=list(inputs),
        agents={},
        phases={},
        flow=[],
        variables={},
    )


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _field(
    name: str,
    input_type: str,
    *,
    required: bool = True,
    default: object | None = None,
    as_content: bool = False,
) -> dict[str, object]:
    spec: dict[str, object] = {
        "name": name,
        "label": name.replace("_", " ").title(),
        "type": input_type,
        "required": required,
    }
    if default is not None:
        spec["default"] = default
    if as_content:
        spec["as_content"] = True
    return spec


def _object_input(
    name: str,
    fields: list[dict[str, object]],
    *,
    required: bool = False,
    multi: bool = False,
    default: object | None = None,
) -> FlowInput:
    return FlowInput(
        name=name,
        label=name.replace("_", " ").title(),
        input_type=InputType.OBJECT,
        required=required,
        multi=multi,
        default=default,
        fields=fields,
    )


def _openmetrics_inputs(
    changes: dict[str, object] | None = None,
    *,
    drop: tuple[str, ...] = (),
) -> dict[str, object]:
    payload: dict[str, object] = {
        "integration": "Acme",
        "prd": "./prd.md",
        "endpoints": [{"name": "a", "url": "http://1"}],
    }
    if changes:
        payload.update(changes)
    for key in drop:
        payload.pop(key, None)
    return payload


# ---------------------------------------------------------------------------
# Built-in and configured flow resolution + runtime value semantics
# ---------------------------------------------------------------------------


def test_load_builtin_api_flow_with_defaults_and_relative_prd(tmp_path, monkeypatch):
    doc_dir = tmp_path / "inputs_dir"
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    prd = doc_dir / "prd.md"
    write(prd, "# Acme Cloud PRD\n")
    input_file = write_json(
        doc_dir / "togo.json",
        {
            "version": 1,
            "flow": "api",
            "inputs": {
                "integration": "Acme Cloud",
                "prd": "./prd.md",
            },
        },
    )
    original_json_bytes = input_file.read_bytes()
    original_prd_bytes = prd.read_bytes()

    monkeypatch.chdir(other_cwd)
    engine = build_core_engine()
    loaded = load_flow_inputs(input_file, engine)

    assert loaded.version == FLOW_INPUTS_SCHEMA_VERSION
    assert loaded.flow.name == "api"
    assert loaded.source == input_file.resolve()
    assert loaded.values == {
        "integration": "Acme Cloud",
        "api_base_url": "",
        "lab_path": "",
        "prd": "# Acme Cloud PRD\n",
    }
    assert input_file.read_bytes() == original_json_bytes
    assert prd.read_bytes() == original_prd_bytes
    assert list(other_cwd.iterdir()) == []


def test_load_builtin_openmetrics_flow_preserves_order_defaults_blanks_and_zero(tmp_path, monkeypatch):
    doc_dir = tmp_path / "demo"
    shared_dir = tmp_path / "shared"
    other_cwd = tmp_path / "other"
    other_cwd.mkdir()
    write(shared_dir / "prd.md", "OpenMetrics requirements")
    input_file = write_json(
        doc_dir / "togo.json",
        {
            "version": 1,
            "flow": "openmetrics",
            "inputs": {
                "integration": "  Acme Exporter  ",
                "prd": "../shared/prd.md",
                "lab_path": "   ",
                "fanout_threshold": 0,
                "max_timeout": None,
                "endpoints": [
                    {"name": "app", "url": "http://localhost:9100/metrics"},
                    {"name": "jobs", "url": "http://localhost:9200/metrics"},
                ],
            },
        },
    )

    monkeypatch.chdir(other_cwd)
    loaded = load_flow_inputs(input_file, build_core_engine())

    assert loaded.flow.name == "openmetrics"
    assert loaded.values == {
        "endpoints": [
            {"name": "app", "url": "http://localhost:9100/metrics"},
            {"name": "jobs", "url": "http://localhost:9200/metrics"},
        ],
        "integration": "Acme Exporter",
        "lab_path": "",
        "fanout_threshold": "0",
        "prd": "OpenMetrics requirements",
    }


def test_load_configured_user_flow_preserves_false_zero_and_defaults(tmp_path):
    user_dir = tmp_path / "user_flows"
    write(user_dir / "ag.md", "---\ntype: agent\nname: custom_ag\nmodel: sonnet\n---\nsys")
    write(user_dir / "prompt.md", "---\ntype: prompt\nname: custom_prompt\n---\n${integration} ${enabled} ${limit}")
    write(
        user_dir / "custom.yaml",
        """\
- type: phase
  config:
    name: custom_phase
    agent: custom_ag
    tasks:
      - name: run
        prompt_ref: custom_prompt
- type: flow
  config:
    name: custom_flow
    inputs:
      - name: integration
        label: Integration
        type: string
        default: default-name
        required: true
      - name: enabled
        label: Enabled
        type: boolean
        required: true
      - name: limit
        label: Limit
        type: number
        required: false
        default: 50
      - name: notes
        label: Notes
        type: string
        required: false
    flow:
      - phase: custom_phase
""",
    )
    doc_dir = tmp_path / "run_inputs"
    write(doc_dir / "prd.md", "Custom flow PRD")
    input_file = write_json(
        doc_dir / "inputs.json",
        {
            "version": 1,
            "flow": "custom_flow",
            "inputs": {
                "enabled": False,
                "limit": 0,
                "notes": "   ",
                "prd": "./prd.md",
            },
        },
    )

    loaded = load_flow_inputs(input_file, build_core_engine(user_dirs=[user_dir]))

    assert loaded.flow.name == "custom_flow"
    assert loaded.values == {
        "integration": "default-name",
        "enabled": "false",
        "limit": "0",
        "prd": "Custom flow PRD",
    }


def test_file_supplied_relative_paths_resolve_beside_json_while_absolute_paths_stay_unchanged(tmp_path, monkeypatch):
    doc_dir = tmp_path / "nested" / "config"
    other_cwd = tmp_path / "cwd"
    other_cwd.mkdir()
    abs_target = (tmp_path / "abs_lab").resolve()
    write(doc_dir / "spec.md", "nested spec")

    flow = resolved_with_inputs(
        "paths",
        FlowInput(name="rel_dir", label="Relative dir", input_type=InputType.PATH, required=False, default=""),
        FlowInput(name="abs_dir", label="Absolute dir", input_type=InputType.PATH, required=False, default=""),
        FlowInput(
            name="targets",
            label="Targets",
            input_type=InputType.OBJECT,
            multi=True,
            fields=[
                {"name": "spec", "label": "Spec", "type": "path", "as_content": True},
                {"name": "out", "label": "Out", "type": "path"},
            ],
        ),
    )
    input_file = write_json(
        doc_dir / "inputs.json",
        {
            "version": 1,
            "flow": "paths",
            "inputs": {
                "rel_dir": "./lab",
                "abs_dir": str(abs_target),
                "targets": [{"spec": "./spec.md", "out": "../out/result"}],
            },
        },
    )

    monkeypatch.chdir(other_cwd)
    loaded = load_flow_inputs(input_file, DictFlowLookup({"paths": flow}))

    assert loaded.values == {
        "rel_dir": str((doc_dir / "lab").resolve()),
        "abs_dir": str(abs_target),
        "targets": [
            {
                "spec": "nested spec",
                "out": str((doc_dir.parent / "out" / "result").resolve()),
            }
        ],
    }


def test_convert_inputs_is_called_once(tmp_path, monkeypatch):
    doc_dir = tmp_path / "doc"
    write(doc_dir / "prd.md", "PRD body")
    input_file = write_json(
        doc_dir / "inputs.json",
        {
            "version": 1,
            "flow": "api",
            "inputs": {"integration": "Acme", "prd": "./prd.md"},
        },
    )
    engine = build_core_engine()
    api_flow = engine.get_flow("api")

    calls = 0
    original_convert = ResolvedFlow.convert_inputs

    def counting_convert(self, values):
        nonlocal calls
        calls += 1
        return original_convert(self, values)

    monkeypatch.setattr(ResolvedFlow, "convert_inputs", counting_convert)
    loaded = load_flow_inputs(input_file, DictFlowLookup({"api": api_flow}))

    assert calls == 1
    assert loaded.values["prd"] == "PRD body"


# ---------------------------------------------------------------------------
# Rejection of malformed files, duplicate keys, envelope errors, and bad inputs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "setup_case,expected_match",
    [
        ("missing", "does not exist"),
        ("directory", "not a file"),
        ("invalid_utf8", "not valid UTF-8"),
        ("malformed_json", "invalid JSON"),
        ("nan_constant", "invalid JSON constant"),
        ("infinity_constant", "invalid JSON constant"),
        ("deep_nesting", "nesting depth"),
    ],
)
def test_rejects_unreadable_or_malformed_json_file(tmp_path, setup_case, expected_match):
    target = tmp_path / "inputs.json"
    if setup_case == "directory":
        target.mkdir()
    elif setup_case == "invalid_utf8":
        target.write_bytes(b"\xff\xfe\x00\x01")
    elif setup_case == "malformed_json":
        target.write_text('{"version": 1, "flow": "api",', encoding="utf-8")
    elif setup_case == "nan_constant":
        target.write_text('{"version": 1, "flow": "api", "inputs": {"max_timeout": NaN}}', encoding="utf-8")
    elif setup_case == "infinity_constant":
        target.write_text('{"version": 1, "flow": "api", "inputs": {"max_timeout": Infinity}}', encoding="utf-8")
    elif setup_case == "deep_nesting":
        depth = 1200
        target.write_text("[" * depth + "]" * depth, encoding="utf-8")

    with pytest.raises(FlowInputError, match=expected_match):
        load_flow_inputs(target, DictFlowLookup({}))


@pytest.mark.parametrize(
    "raw_json,expected_field",
    [
        ('{"version": 1, "version": 1, "flow": "api", "inputs": {}}', "version"),
        (
            '{"version": 1, "flow": "api", "inputs": {"integration": "A", "integration": "B"}}',
            "inputs.integration",
        ),
        (
            '{"version": 1, "flow": "openmetrics", "inputs": {"endpoints": ['
            '{"name": "app", "url": "http://1"}, '
            '{"name": "jobs", "url": "http://2", "url": "http://3"}]}}',
            "inputs.endpoints[1].url",
        ),
    ],
    ids=["top-level", "inputs", "nested-list-object"],
)
def test_rejects_duplicate_keys_with_field_path(tmp_path, raw_json, expected_field):
    input_file = tmp_path / "dup.json"
    input_file.write_text(raw_json, encoding="utf-8")

    with pytest.raises(FlowInputError) as exc_info:
        load_flow_inputs(input_file, DictFlowLookup({}))

    assert exc_info.value.field == expected_field
    assert expected_field in str(exc_info.value)


@pytest.mark.parametrize(
    "payload,expected_field",
    [
        ([], None),
        ({"version": 1, "flow": "api", "inputs": {}, "model": "opus"}, "model"),
        ({"version": 1, "flow": "api", "inputs": {}, "credentials": {"api_key": "SECRET_TOKEN"}}, "credentials"),
        ({"flow": "api", "inputs": {}}, "version"),
        ({"version": 2, "flow": "api", "inputs": {}}, "version"),
        ({"version": "1", "flow": "api", "inputs": {}}, "version"),
        ({"version": True, "flow": "api", "inputs": {}}, "version"),
        ({"version": 1.0, "flow": "api", "inputs": {}}, "version"),
        ({"version": 1, "inputs": {}}, "flow"),
        ({"version": 1, "flow": 123, "inputs": {}}, "flow"),
        ({"version": 1, "flow": "   ", "inputs": {}}, "flow"),
        ({"version": 1, "flow": "unknown_flow", "inputs": {}}, "flow"),
        ({"version": 1, "flow": "api"}, "inputs"),
        ({"version": 1, "flow": "api", "inputs": []}, "inputs"),
    ],
    ids=[
        "non-object-root",
        "undeclared-model",
        "undeclared-credentials",
        "missing-version",
        "unsupported-version",
        "string-version",
        "bool-version",
        "float-version",
        "missing-flow",
        "non-string-flow",
        "blank-flow",
        "unknown-flow",
        "missing-inputs",
        "non-object-inputs",
    ],
)
def test_rejects_invalid_envelope_without_echoing_sensitive_values(tmp_path, payload, expected_field):
    input_file = write_json(tmp_path / "bad.json", payload)

    with pytest.raises(FlowInputError) as exc_info:
        load_flow_inputs(input_file, build_core_engine())

    assert exc_info.value.field == expected_field
    assert "SECRET_TOKEN" not in str(exc_info.value)


@pytest.mark.parametrize(
    "changes,drop,expected_field",
    [
        ({"extra": "SECRET_VALUE"}, (), "inputs.extra"),
        (
            {
                "endpoints": [
                    {"name": "a", "url": "http://1"},
                    {"name": "b", "url": "http://2", "secret": "SECRET_VALUE"},
                ]
            },
            (),
            "inputs.endpoints[1].secret",
        ),
        (
            {"endpoints": [{"name": "a", "url": "http://1"}, {"name": "b", "url": 9200}]},
            (),
            "inputs.endpoints[1].url",
        ),
        (
            {"endpoints": [{"name": "a", "url": "http://1"}, {"name": "b"}]},
            (),
            "inputs.endpoints[1].url",
        ),
        (
            {"endpoints": [{"name": "a", "url": "http://1"}, {"name": "b", "url": "   "}]},
            (),
            "inputs.endpoints[1].url",
        ),
        ({"endpoints": []}, (), "inputs.endpoints"),
        ({"endpoints": "http://1"}, (), "inputs.endpoints"),
        ({"endpoints": [None]}, (), "inputs.endpoints[0]"),
        ({"fanout_threshold": "100"}, (), "inputs.fanout_threshold"),
        ({"fanout_threshold": True}, (), "inputs.fanout_threshold"),
        ({"integration": 12345}, (), "inputs.integration"),
        ({"integration": "   "}, (), "inputs.integration"),
        ({}, ("integration",), "inputs.integration"),
        ({"prd": None}, (), "inputs.prd"),
        ({"prd": 42}, (), "inputs.prd"),
    ],
    ids=[
        "undeclared-input",
        "undeclared-object-field",
        "wrong-type-nested-url",
        "missing-nested-url",
        "blank-nested-url",
        "empty-required-multi",
        "non-list-multi",
        "null-multi-item",
        "string-for-number",
        "bool-for-number",
        "int-for-string",
        "blank-required-string",
        "missing-required-string",
        "null-required-path",
        "int-for-path",
    ],
)
def test_rejects_invalid_openmetrics_inputs_with_field_path_and_no_secret_echo(tmp_path, changes, drop, expected_field):
    write(tmp_path / "prd.md", "PRD")
    input_file = write_json(
        tmp_path / "inputs.json",
        {"version": 1, "flow": "openmetrics", "inputs": _openmetrics_inputs(changes, drop=drop)},
    )

    with pytest.raises(FlowInputError) as exc_info:
        load_flow_inputs(input_file, build_core_engine())

    assert exc_info.value.field == expected_field
    assert expected_field in str(exc_info.value)
    assert "SECRET_VALUE" not in str(exc_info.value)


def test_rejects_non_boolean_for_boolean_input():
    flow = resolved_with_inputs(
        "bools",
        FlowInput(name="enabled", label="Enabled", input_type=InputType.BOOLEAN, required=True),
    )

    with pytest.raises(FlowInputError) as exc_info:
        prepare_flow_inputs(flow, {"enabled": "true"})

    assert exc_info.value.field == "inputs.enabled"


@pytest.mark.parametrize(
    "case,expected_match",
    [
        ("missing", "does not exist"),
        ("directory", "not a file"),
        ("invalid_utf8", "not valid UTF-8"),
    ],
)
def test_rejects_unreadable_content_file_with_field_path(tmp_path, case, expected_match):
    prd_target = tmp_path / "prd.md"
    if case == "directory":
        prd_target.mkdir()
    elif case == "invalid_utf8":
        prd_target.write_bytes(b"\x80\x81\x82")

    input_file = write_json(
        tmp_path / "inputs.json",
        {
            "version": 1,
            "flow": "api",
            "inputs": {"integration": "Acme", "prd": "./prd.md"},
        },
    )

    with pytest.raises(FlowInputError, match=expected_match) as exc_info:
        load_flow_inputs(input_file, build_core_engine())

    assert exc_info.value.field == "inputs.prd"
    assert "inputs.prd" in str(exc_info.value)


def test_partial_object_and_multi_defaults_preserve_parent_precedence_and_declared_paths(tmp_path, monkeypatch):
    doc_dir = tmp_path / "doc"
    other_cwd = tmp_path / "cwd"
    other_cwd.mkdir()

    flow = resolved_with_inputs(
        "defaults_flow",
        _object_input(
            "server",
            [
                _field("host", "string"),
                _field("port", "number", required=False, default=80),
                _field("token", "string"),
                _field("config_dir", "path", required=False),
                _field("tls", "boolean", required=False),
            ],
            default={"host": "localhost", "port": 9000, "token": "from-parent", "config_dir": "declared/server"},
        ),
        _object_input(
            "endpoints",
            [
                _field("host", "string"),
                _field("port", "number", required=False, default=80),
                _field("config_dir", "path", required=False),
                _field("enabled", "boolean", required=False),
            ],
            required=True,
            multi=True,
            default=[
                {"host": "first.local", "port": 9100, "config_dir": "declared/ep0"},
                {"host": "second.local", "port": 9200, "config_dir": "declared/ep1"},
            ],
        ),
        FlowInput(name="dry_run", label="Dry run", input_type=InputType.BOOLEAN, required=False),
    )

    input_file = write_json(
        doc_dir / "inputs.json",
        {
            "version": 1,
            "flow": "defaults_flow",
            "inputs": {
                "server": {"host": "prod.example"},
                "endpoints": [
                    {"host": "app.example"},
                    {"host": "jobs.example", "port": 0, "config_dir": "./ep1_dir", "enabled": False},
                    {"host": "extra.example"},
                ],
            },
        },
    )

    monkeypatch.chdir(other_cwd)
    loaded = load_flow_inputs(input_file, DictFlowLookup({"defaults_flow": flow}))

    assert loaded.values == {
        "server": {
            "host": "prod.example",
            "port": "9000",
            "token": "from-parent",
            "config_dir": "declared/server",
            "tls": "false",
        },
        "endpoints": [
            {
                "host": "app.example",
                "port": "9100",
                "config_dir": "declared/ep0",
                "enabled": "false",
            },
            {
                "host": "jobs.example",
                "port": "0",
                "config_dir": str((doc_dir / "ep1_dir").resolve()),
                "enabled": "false",
            },
            {
                "host": "extra.example",
                "port": "80",
                "enabled": "false",
            },
        ],
        "dry_run": "false",
    }


def test_explicitly_cleared_object_fields_do_not_restore_parent_defaults():
    flow = resolved_with_inputs(
        "cleared_fields",
        _object_input(
            "server",
            [
                _field("host", "string"),
                _field("note", "string", required=False),
                _field("tag", "string", required=False, default="field-tag"),
                _field("port", "number", required=False, default=80),
            ],
            default={"host": "localhost", "note": "parent-note", "tag": "parent-tag", "port": 9000},
        ),
        _object_input(
            "endpoints",
            [
                _field("host", "string"),
                _field("note", "string", required=False),
                _field("tag", "string", required=False, default="field-tag"),
            ],
            required=True,
            multi=True,
            default=[
                {"host": "a.local", "note": "ep0-note", "tag": "ep0-tag"},
                {"host": "b.local", "note": "ep1-note", "tag": "ep1-tag"},
            ],
        ),
    )

    assert prepare_flow_inputs(
        flow,
        {
            "server": {"host": "prod.example", "note": "", "tag": "   ", "port": None},
            "endpoints": [
                {"host": "app.example"},
                {"host": "jobs.example", "note": None, "tag": ""},
            ],
        },
    ) == {
        "server": {"host": "prod.example", "tag": "field-tag", "port": "80"},
        "endpoints": [
            {"host": "app.example", "note": "ep0-note", "tag": "ep0-tag"},
            {"host": "jobs.example", "tag": "field-tag"},
        ],
    }


def test_null_optional_boolean_child_clears_parent_default_and_uses_switch_fallback():
    flow = resolved_with_inputs(
        "null_bool_child",
        _object_input(
            "server",
            [
                _field("host", "string"),
                _field("tls", "boolean", required=False),
                _field("verify", "boolean", required=False, default=True),
            ],
            default={"host": "localhost", "tls": True, "verify": False},
        ),
    )

    assert prepare_flow_inputs(flow, {"server": {"host": "example"}}) == {
        "server": {"host": "example", "tls": "true", "verify": "false"},
    }
    assert prepare_flow_inputs(flow, {"server": {"host": "example", "tls": None, "verify": None}}) == {
        "server": {"host": "example", "tls": "false", "verify": "true"},
    }


def test_required_boolean_without_default_is_still_rejected_when_omitted():
    flow = resolved_with_inputs(
        "req_bool",
        FlowInput(name="confirm", label="Confirm", input_type=InputType.BOOLEAN, required=True),
    )

    with pytest.raises(FlowInputError) as exc_info:
        prepare_flow_inputs(flow, {})

    assert exc_info.value.field == "inputs.confirm"


def test_omitted_optional_object_without_parent_default_aligns_with_untouched_editor():
    flow = resolved_with_inputs(
        "omitted_objects",
        _object_input(
            "server",
            [
                _field("name", "string", required=False, default="  example  "),
                _field("port", "number", required=False, default=80),
                _field("tls", "boolean"),
            ],
        ),
        _object_input(
            "empty_obj",
            [
                _field("host", "string"),
                _field("note", "string", required=False, default=""),
            ],
        ),
        _object_input(
            "extra_servers",
            [
                _field("port", "number", required=False, default=80),
                _field("tls", "boolean", required=False),
            ],
            multi=True,
        ),
    )

    assert prepare_flow_inputs(flow, {}) == {
        "server": {"name": "example", "port": "80", "tls": "false"},
    }

    required_obj_flow = resolved_with_inputs(
        "req_obj",
        _object_input("server", [_field("port", "number", required=False, default=80)], required=True),
    )
    with pytest.raises(FlowInputError) as exc_info:
        prepare_flow_inputs(required_obj_flow, {})

    assert exc_info.value.field == "inputs.server"


@pytest.mark.parametrize(
    "flow_input,expected",
    [
        (
            FlowInput(name="topic", label="Topic", input_type=InputType.STRING, required=True, default="  hello  "),
            {"topic": "hello"},
        ),
        (
            FlowInput(name="rate", label="Rate", input_type=InputType.NUMBER, required=False, default="  12.50  "),
            {"rate": "12.50"},
        ),
        (
            FlowInput(name="note", label="Note", input_type=InputType.STRING, required=False, default=""),
            {"note": ""},
        ),
        (
            FlowInput(
                name="tags",
                label="Tags",
                input_type=InputType.STRING,
                multi=True,
                required=False,
                default=["  first  ", "second"],
            ),
            {"tags": ["first", "second"]},
        ),
        (
            FlowInput(
                name="paths",
                label="Paths",
                input_type=InputType.PATH,
                multi=True,
                required=False,
                default=["  declared/a  ", "declared/b"],
            ),
            {"paths": ["declared/a", "declared/b"]},
        ),
        (
            FlowInput(
                name="flags",
                label="Flags",
                input_type=InputType.BOOLEAN,
                multi=True,
                required=False,
                default=[False, True],
            ),
            {"flags": ["false", "true"]},
        ),
        (
            FlowInput(
                name="limits",
                label="Limits",
                input_type=InputType.NUMBER,
                multi=True,
                required=False,
                default=[0, 10],
            ),
            {"limits": ["0", "10"]},
        ),
        (
            FlowInput(name="empty_tags", label="Empty tags", input_type=InputType.STRING, multi=True, required=False),
            {},
        ),
    ],
    ids=[
        "trimmed-single-string",
        "trimmed-string-number-default",
        "optional-empty-string",
        "trimmed-multi-string",
        "declared-multi-path",
        "multi-bool-false-order",
        "multi-number-zero-order",
        "optional-multi-no-default",
    ],
)
def test_omitted_scalar_and_multi_defaults_normalize_consistently(tmp_path, flow_input, expected):
    flow = resolved_with_inputs("scalar_defaults", flow_input)

    assert prepare_flow_inputs(flow, {}, base_dir=tmp_path) == expected


@pytest.mark.parametrize(
    "flow_input,expected_field",
    [
        (
            FlowInput(name="topic", label="Topic", input_type=InputType.STRING, required=True, default="   "),
            "inputs.topic",
        ),
        (
            FlowInput(name="spec", label="Spec", input_type=InputType.PATH, required=True, default="   "),
            "inputs.spec",
        ),
        (
            FlowInput(
                name="tags",
                label="Tags",
                input_type=InputType.STRING,
                multi=True,
                required=False,
                default=["ok", "   "],
            ),
            "inputs.tags[1]",
        ),
        (
            FlowInput(
                name="paths",
                label="Paths",
                input_type=InputType.PATH,
                multi=True,
                required=True,
                default=["   "],
            ),
            "inputs.paths[0]",
        ),
    ],
    ids=["required-blank-string", "required-blank-path", "multi-blank-string-row", "multi-blank-path-row"],
)
def test_omitted_blank_required_or_multi_row_defaults_are_rejected(flow_input, expected_field):
    flow = resolved_with_inputs("blank_defaults", flow_input)

    with pytest.raises(FlowInputError) as exc_info:
        prepare_flow_inputs(flow, {})

    assert exc_info.value.field == expected_field


def test_unknown_and_broken_flow_errors_do_not_echo_sentinel_or_unrelated_config_notes(tmp_path):
    user_dir = tmp_path / "user_flows"
    write(user_dir / "unrelated_broken.yaml", ":\n  - [unparseable\n")
    write(
        user_dir / "broken_sentinel_flow.yaml",
        """\
type: flow
config:
  name: SECRET_BROKEN_FLOW_SENTINEL
  flow:
    - phase: missing_phase
""",
    )
    engine = build_core_engine(user_dirs=[user_dir])

    unknown_file = write_json(
        tmp_path / "unknown.json",
        {"version": 1, "flow": "SECRET_UNKNOWN_FLOW_SENTINEL", "inputs": {}},
    )
    with pytest.raises(FlowInputError) as unknown_exc:
        load_flow_inputs(unknown_file, engine)

    assert unknown_exc.value.field == "flow"
    assert "SECRET_UNKNOWN_FLOW_SENTINEL" not in str(unknown_exc.value)
    assert "unrelated_broken.yaml" not in str(unknown_exc.value)

    broken_file = write_json(
        tmp_path / "broken.json",
        {"version": 1, "flow": "SECRET_BROKEN_FLOW_SENTINEL", "inputs": {}},
    )
    with pytest.raises(FlowInputError, match="flow configuration is invalid") as broken_exc:
        load_flow_inputs(broken_file, engine)

    assert broken_exc.value.field == "flow"
    assert "SECRET_BROKEN_FLOW_SENTINEL" not in str(broken_exc.value)
    assert "missing_phase" not in str(broken_exc.value)


def test_large_finite_json_integer_is_accepted_without_float_overflow(tmp_path):
    large_int = 10**400
    flow = resolved_with_inputs(
        "big_num",
        FlowInput(name="count", label="Count", input_type=InputType.NUMBER, required=True),
    )
    input_file = write_json(
        tmp_path / "big.json",
        {"version": 1, "flow": "big_num", "inputs": {"count": large_int}},
    )

    loaded = load_flow_inputs(input_file, DictFlowLookup({"big_num": flow}))

    assert loaded.values == {"count": str(large_int)}


def test_oversized_json_integer_literal_raises_flow_input_error(tmp_path):
    input_file = tmp_path / "huge.json"
    input_file.write_text(
        '{"version": 1, "flow": "api", "inputs": {"max_timeout": ' + ("9" * 5000) + "}}",
        encoding="utf-8",
    )

    with pytest.raises(FlowInputError, match="invalid JSON numeric value"):
        load_flow_inputs(input_file, DictFlowLookup({}))


@pytest.mark.parametrize(
    "inputs_payload,expected_field",
    [
        ({"integration": "Acme", "prd": "./prd\x00.md"}, "inputs.prd"),
        ({"integration": "Acme", "prd": "/abs/prd\x00.md"}, "inputs.prd"),
        ({"integration": "Acme", "prd": "./prd.md", "lab_path": "./lab\x00"}, "inputs.lab_path"),
    ],
    ids=["relative-prd-nul", "absolute-prd-nul", "relative-lab-nul"],
)
def test_paths_with_embedded_nul_raise_flow_input_error_with_field(tmp_path, inputs_payload, expected_field):
    write(tmp_path / "prd.md", "PRD")
    input_file = write_json(
        tmp_path / "embedded_nul.json",
        {"version": 1, "flow": "api", "inputs": inputs_payload},
    )

    with pytest.raises(FlowInputError, match="must be a valid path") as exc_info:
        load_flow_inputs(input_file, build_core_engine())

    assert exc_info.value.field == expected_field


def test_input_file_path_with_embedded_nul_raises_flow_input_error():
    with pytest.raises(FlowInputError, match="input path is not valid"):
        load_flow_inputs("bad\x00.json", DictFlowLookup({}))


@pytest.mark.parametrize(
    "raw_literal",
    ["9007199254740993.0", "1e-400", "1.23400e+03"],
)
def test_json_decimal_and_exponent_literals_preserve_exact_runtime_strings(tmp_path, raw_literal):
    flow = resolved_with_inputs(
        "precision",
        FlowInput(name="amount", label="Amount", input_type=InputType.NUMBER, required=True),
    )
    input_file = tmp_path / "precision.json"
    input_file.write_text(
        f'{{"version": 1, "flow": "precision", "inputs": {{"amount": {raw_literal}}}}}',
        encoding="utf-8",
    )

    loaded = load_flow_inputs(input_file, DictFlowLookup({"precision": flow}))

    assert loaded.values == {"amount": raw_literal}


def test_out_of_range_json_exponent_raises_field_flow_input_error(tmp_path):
    flow = resolved_with_inputs(
        "precision",
        FlowInput(name="amount", label="Amount", input_type=InputType.NUMBER, required=True),
    )
    input_file = tmp_path / "huge_exp.json"
    input_file.write_text(
        '{"version": 1, "flow": "precision", "inputs": {"amount": 1e99999999999999999999}}',
        encoding="utf-8",
    )

    with pytest.raises(FlowInputError, match="must be a number") as exc_info:
        load_flow_inputs(input_file, DictFlowLookup({"precision": flow}))

    assert exc_info.value.field == "inputs.amount"


def test_optional_object_with_all_blank_children_is_omitted_while_populated_or_multi_still_validates():
    flow = resolved_with_inputs(
        "blank_obj",
        FlowInput(
            name="endpoint",
            label="Endpoint",
            input_type=InputType.OBJECT,
            required=False,
            fields=[
                {"name": "url", "label": "URL", "type": "string", "required": True},
                {"name": "retries", "label": "Retries", "type": "number", "required": False},
            ],
        ),
        FlowInput(
            name="endpoints",
            label="Endpoints",
            input_type=InputType.OBJECT,
            multi=True,
            required=False,
            fields=[
                {"name": "url", "label": "URL", "type": "string", "required": True},
            ],
        ),
    )

    assert prepare_flow_inputs(flow, {"endpoint": {"url": " ", "retries": None}}) == {}

    with pytest.raises(FlowInputError) as populated_exc:
        prepare_flow_inputs(flow, {"endpoint": {"url": " ", "retries": 0}})
    assert populated_exc.value.field == "inputs.endpoint.url"

    with pytest.raises(FlowInputError) as type_exc:
        prepare_flow_inputs(flow, {"endpoint": {"url": 123}})
    assert type_exc.value.field == "inputs.endpoint.url"

    with pytest.raises(FlowInputError) as multi_exc:
        prepare_flow_inputs(flow, {"endpoints": [{"url": " "}]})
    assert multi_exc.value.field == "inputs.endpoints[0].url"

    optional_rows_flow = resolved_with_inputs(
        "opt_rows",
        _object_input(
            "notes",
            [
                _field("text", "string", required=False),
                _field("retries", "number", required=False),
                _field("enabled", "boolean", required=False),
            ],
            multi=True,
        ),
    )
    assert prepare_flow_inputs(optional_rows_flow, {"notes": []}) == {}
    assert prepare_flow_inputs(optional_rows_flow, {"notes": [{"retries": 0}, {"enabled": False}]}) == {
        "notes": [{"retries": "0", "enabled": "false"}, {"enabled": "false"}]
    }

    all_blank_rows_flow = resolved_with_inputs(
        "all_blank_rows",
        _object_input("notes", [_field("text", "string", required=False)], multi=True),
    )
    for blank_row in ({}, {"text": " "}):
        with pytest.raises(FlowInputError, match="item cannot be empty") as blank_exc:
            prepare_flow_inputs(all_blank_rows_flow, {"notes": [blank_row]})
        assert blank_exc.value.field == "inputs.notes[0]"


@pytest.mark.skipif(os.name != "posix", reason="POSIX path component lookup does not collapse missing/file parents")
def test_relative_content_and_document_paths_preserve_parent_component_lookup(tmp_path):
    doc_dir = tmp_path / "doc"
    (doc_dir / "existing").mkdir(parents=True)
    write(doc_dir / "prd.md", "Neighbor PRD")
    write(doc_dir / "marker", "regular file")
    flow = resolved_with_inputs(
        "content_paths",
        FlowInput(name="prd", label="PRD", input_type=InputType.PATH, as_content=True),
        FlowInput(name="out", label="Out", input_type=InputType.PATH, required=False, default=""),
        _object_input("docs", [_field("spec", "path", as_content=True)], multi=True, required=False),
    )
    lookup = DictFlowLookup({"content_paths": flow})

    valid_json = write_json(
        doc_dir / "togo.json",
        {
            "version": 1,
            "flow": "content_paths",
            "inputs": {
                "prd": "existing/../prd.md",
                "out": "future/../output",
                "docs": [{"spec": "existing/../prd.md"}],
            },
        },
    )
    loaded = load_flow_inputs(valid_json, lookup)
    assert loaded.source == valid_json.resolve()
    assert loaded.values == {
        "prd": "Neighbor PRD",
        "out": str((doc_dir / "output").resolve()),
        "docs": [{"spec": "Neighbor PRD"}],
    }

    for bad_doc in (doc_dir / "missing" / ".." / "togo.json", doc_dir / "marker" / ".." / "togo.json"):
        with pytest.raises(FlowInputError, match="does not exist"):
            load_flow_inputs(bad_doc, lookup)

    for bad_rel in ("missing/../prd.md", "marker/../prd.md"):
        bad_json = write_json(
            doc_dir / "bad.json",
            {"version": 1, "flow": "content_paths", "inputs": {"prd": bad_rel}},
        )
        with pytest.raises(FlowInputError) as exc_info:
            load_flow_inputs(bad_json, lookup)
        assert exc_info.value.field == "inputs.prd"

    bad_nested = write_json(
        doc_dir / "bad_nested.json",
        {
            "version": 1,
            "flow": "content_paths",
            "inputs": {"prd": "./prd.md", "docs": [{"spec": "missing/../prd.md"}]},
        },
    )
    with pytest.raises(FlowInputError) as nested_exc:
        load_flow_inputs(bad_nested, lookup)
    assert nested_exc.value.field == "inputs.docs[0].spec"


def test_symlink_repointed_after_json_read_keeps_original_document_base_and_prd(tmp_path, monkeypatch):
    dir_one = tmp_path / "one"
    dir_two = tmp_path / "two"
    write(dir_one / "prd.md", "PRD one")
    write(dir_two / "prd.md", "PRD two")
    doc_one = write_json(
        dir_one / "togo.json",
        {"version": 1, "flow": "api", "inputs": {"integration": "One", "prd": "./prd.md"}},
    )
    doc_two = write_json(
        dir_two / "togo.json",
        {"version": 1, "flow": "api", "inputs": {"integration": "Two", "prd": "./prd.md"}},
    )
    link = tmp_path / "launch.json"
    try:
        link.symlink_to(doc_one)
    except OSError:
        pytest.skip("symlinks are not supported in this environment")

    original_read_text = Path.read_text

    def repoint_after_json_read(self: Path, *args, **kwargs) -> str:
        text = original_read_text(self, *args, **kwargs)
        if self.name in {"launch.json", "togo.json"} and link.resolve() == doc_one.resolve():
            link.unlink()
            link.symlink_to(doc_two)
        return text

    monkeypatch.setattr(Path, "read_text", repoint_after_json_read)
    loaded = load_flow_inputs(link, build_core_engine())

    assert loaded.source == doc_one.resolve()
    assert loaded.values["integration"] == "One"
    assert loaded.values["prd"] == "PRD one"


@pytest.mark.parametrize(
    "server_payload",
    [{}, {"enabled": None}],
    ids=["empty-object", "null-required-boolean"],
)
def test_supplied_optional_object_with_required_boolean_is_not_omitted(server_payload):
    flow = resolved_with_inputs(
        "req_bool_obj",
        FlowInput(
            name="server",
            label="Server",
            input_type=InputType.OBJECT,
            required=False,
            fields=[
                {"name": "enabled", "label": "Enabled", "type": "boolean", "required": True},
            ],
        ),
    )

    with pytest.raises(FlowInputError) as exc_info:
        prepare_flow_inputs(flow, {"server": server_payload})

    assert exc_info.value.field == "inputs.server.enabled"
    assert prepare_flow_inputs(flow, {"server": {"enabled": False}}) == {"server": {"enabled": "false"}}
    assert prepare_flow_inputs(flow, {}) == {"server": {"enabled": "false"}}


def test_formatted_tracebacks_do_not_expose_submitted_values_or_unrelated_config_notes(tmp_path):
    user_dir = tmp_path / "user_flows"
    write(user_dir / "unrelated_broken.yaml", ":\n  - [unparseable\n")
    engine = build_core_engine(user_dirs=[user_dir])

    missing_prd_file = write_json(
        tmp_path / "missing_prd.json",
        {
            "version": 1,
            "flow": "api",
            "inputs": {"integration": "Acme", "prd": "./SECRET_PRD_SENTINEL.md"},
        },
    )
    with pytest.raises(FlowInputError) as prd_exc:
        load_flow_inputs(missing_prd_file, engine)
    prd_tb = "".join(traceback.format_exception(prd_exc.value))
    assert prd_exc.value.field == "inputs.prd"
    assert "SECRET_PRD_SENTINEL.md" not in prd_tb

    unknown_flow_file = write_json(
        tmp_path / "unknown_flow.json",
        {"version": 1, "flow": "SECRET_FLOW_SENTINEL", "inputs": {}},
    )
    with pytest.raises(FlowInputError) as flow_exc:
        load_flow_inputs(unknown_flow_file, engine)
    flow_tb = "".join(traceback.format_exception(flow_exc.value))
    assert flow_exc.value.field == "flow"
    assert "SECRET_FLOW_SENTINEL" not in flow_tb
    assert "unrelated_broken.yaml" not in flow_tb


@pytest.mark.parametrize(
    "raw_json,expected_field",
    [
        ('{"version": 1, "flow": "bad\\ud800flow", "inputs": {}}', "flow"),
        (
            '{"version": 1, "flow": "api", "inputs": {"integration": "bad\\ud800name", "prd": "./prd.md"}}',
            "inputs.integration",
        ),
        (
            '{"version": 1, "flow": "api", "inputs": {"integration": "Acme", "prd": "./bad\\ud800.md"}}',
            "inputs.prd",
        ),
        (
            '{"version": 1, "flow": "openmetrics", "inputs": {"integration": "Acme", "prd": "./prd.md", '
            '"endpoints": [{"name": "a", "url": "http://1"}, {"name": "b", "url": "http://\\ud800"}]}}',
            "inputs.endpoints[1].url",
        ),
    ],
    ids=["flow", "string", "path", "nested-string"],
)
def test_unpaired_unicode_surrogates_are_rejected_with_field_path(tmp_path, raw_json, expected_field):
    write(tmp_path / "prd.md", "PRD")
    input_file = tmp_path / "surrogate.json"
    input_file.write_text(raw_json, encoding="utf-8")

    with pytest.raises(FlowInputError, match="valid Unicode") as exc_info:
        load_flow_inputs(input_file, build_core_engine())

    assert exc_info.value.field == expected_field
    assert exc_info.value.__cause__ is None


def test_valid_unicode_surrogate_pair_is_accepted(tmp_path):
    write(tmp_path / "prd.md", "PRD")
    input_file = tmp_path / "emoji.json"
    input_file.write_text(
        '{"version": 1, "flow": "api", "inputs": {"integration": "Acme \\ud83d\\ude80", "prd": "./prd.md"}}',
        encoding="utf-8",
    )

    loaded = load_flow_inputs(input_file, build_core_engine())

    assert loaded.values["integration"] == "Acme \U0001f680"


def test_importing_inputs_module_does_not_import_textual_or_click():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, ddev.ai.config.inputs; "
                "assert 'textual' not in sys.modules, 'textual was imported'; "
                "assert 'click' not in sys.modules, 'click was imported'"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
