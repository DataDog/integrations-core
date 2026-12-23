# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import json
import subprocess
import sys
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
    "inputs_payload,expected_field",
    [
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [{"name": "a", "url": "http://1"}],
                "extra": "SECRET_VALUE",
            },
            "inputs.extra",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [
                    {"name": "a", "url": "http://1"},
                    {"name": "b", "url": "http://2", "secret": "SECRET_VALUE"},
                ],
            },
            "inputs.endpoints[1].secret",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [
                    {"name": "a", "url": "http://1"},
                    {"name": "b", "url": 9200},
                ],
            },
            "inputs.endpoints[1].url",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [
                    {"name": "a", "url": "http://1"},
                    {"name": "b"},
                ],
            },
            "inputs.endpoints[1].url",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [
                    {"name": "a", "url": "http://1"},
                    {"name": "b", "url": "   "},
                ],
            },
            "inputs.endpoints[1].url",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [],
            },
            "inputs.endpoints",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": "http://1",
            },
            "inputs.endpoints",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [None],
            },
            "inputs.endpoints[0]",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [{"name": "a", "url": "http://1"}],
                "fanout_threshold": "100",
            },
            "inputs.fanout_threshold",
        ),
        (
            {
                "integration": "Acme",
                "prd": "./prd.md",
                "endpoints": [{"name": "a", "url": "http://1"}],
                "fanout_threshold": True,
            },
            "inputs.fanout_threshold",
        ),
        (
            {
                "integration": 12345,
                "prd": "./prd.md",
                "endpoints": [{"name": "a", "url": "http://1"}],
            },
            "inputs.integration",
        ),
        (
            {
                "integration": "   ",
                "prd": "./prd.md",
                "endpoints": [{"name": "a", "url": "http://1"}],
            },
            "inputs.integration",
        ),
        (
            {
                "prd": "./prd.md",
                "endpoints": [{"name": "a", "url": "http://1"}],
            },
            "inputs.integration",
        ),
        (
            {
                "integration": "Acme",
                "prd": None,
                "endpoints": [{"name": "a", "url": "http://1"}],
            },
            "inputs.prd",
        ),
        (
            {
                "integration": "Acme",
                "prd": 42,
                "endpoints": [{"name": "a", "url": "http://1"}],
            },
            "inputs.prd",
        ),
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
def test_rejects_invalid_openmetrics_inputs_with_field_path_and_no_secret_echo(
    tmp_path, inputs_payload, expected_field
):
    write(tmp_path / "prd.md", "PRD")
    input_file = write_json(
        tmp_path / "inputs.json",
        {"version": 1, "flow": "openmetrics", "inputs": inputs_payload},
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
