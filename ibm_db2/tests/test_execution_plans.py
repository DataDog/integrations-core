# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from datadog_checks.base.utils.db.query_metrics import ObfuscationResult
from datadog_checks.base.utils.serialization import json
from datadog_checks.ibm_db2 import execution_plans

pytestmark = pytest.mark.unit


@pytest.fixture
def explain_rows() -> dict:
    # Captured on Db2 11.5.5.1. Use synthetic text to exercise redaction without storing the predicate Db2 returned.
    rows = json.loads((Path(__file__).parent / 'fixtures' / 'explain_index_lookup.json').read_bytes())
    rows['predicates'][0]['predicate_text'] = "(Q1.ID = 'synthetic-canary') /* 'synthetic-canary' */"
    rows['arguments'].append({'operator_id': 3, 'argument_type': 'RMTQTXT', 'argument_value': 'synthetic-canary'})
    for obj in rows['objects']:
        obj['statistics_time'] = datetime.fromisoformat(obj['statistics_time'])
    return rows


def test_plan_definition_preserves_graph_without_raw_explain_text(explain_rows: dict, monkeypatch: pytest.MonkeyPatch):
    obfuscated = ObfuscationResult('( Q1.ID = ? )', 'unused', [], [], ['synthetic-canary'])
    obfuscate = Mock(return_value=obfuscated)
    monkeypatch.setattr(execution_plans, 'obfuscate_statement', obfuscate)

    plan = execution_plans.build_plan_definition(**explain_rows)

    root, fetch, index = plan['operators']
    assert (plan['explain_level'], plan['queryopt'], plan['isolation']) == ('S', 5, 'CS')
    assert plan['total_cost'] == pytest.approx(13.5388574600)
    assert [op['operator_type'].strip() for op in plan['operators']] == ['RETURN', 'FETCH', 'IXSCAN']
    assert root['inputs'] == [{'source_type': 'O', 'source_id': 2, 'stream_count': 1.0}]
    assert fetch['inputs'] == [
        {'source_type': 'O', 'source_id': 3, 'stream_count': 1.0},
        {'source_type': 'D', 'object_schema': 'DB2INST1', 'object_name': 'DB2PLAN_SPIKE', 'stream_count': 26404.0},
    ]
    assert root['stream_count'] is None
    assert fetch['stream_count'] == index['stream_count'] == 1.0
    assert (index['total_cost'], index['first_row_cost']) == pytest.approx((6.7724576, 6.7722950))
    assert index['inputs'] == [
        {'source_type': 'D', 'object_schema': 'DB2INST1', 'object_name': 'DDPLANSPIKE_IDX', 'stream_count': 26404.0}
    ]
    args = {arg['argument_type']: arg['argument_value'] for arg in index['arguments']}
    assert args['SCANDIR'] == 'FORWARD'
    assert 'RMTQTXT' not in args
    start, stop = index['predicates']
    assert (start['how_applied'].strip(), start['relop_type']) == ('START', 'EQ')
    assert start['filter_factor'] == pytest.approx(3.787305104197003e-05)
    assert start['predicate_text'] == '( Q1.ID = ? )'
    assert stop['how_applied'].strip() == 'STOP'
    assert 'predicate_text' not in stop
    assert plan['objects'] == explain_rows['objects']
    assert 'synthetic-canary' not in str(json.dumps(plan, default=str))
    obfuscate.assert_called_once_with(
        explain_rows['predicates'][0]['predicate_text'], execution_plans.OBFUSCATION_OPTIONS
    )


@pytest.mark.parametrize('oversize', [False, True])
def test_unusable_predicate_keeps_only_safe_fields(explain_rows: dict, monkeypatch: pytest.MonkeyPatch, oversize: bool):
    obfuscate = Mock(return_value=None)
    monkeypatch.setattr(execution_plans, 'obfuscate_statement', obfuscate)
    if oversize:
        explain_rows['predicates'][0]['predicate_text'] = 'é' * (execution_plans.MAX_PREDICATE_BYTES // 2 + 1)

    plan = execution_plans.build_plan_definition(**explain_rows)

    start, stop = plan['operators'][2]['predicates']
    assert start['how_applied'].strip() == 'START'
    assert start['relop_type'] == 'EQ'
    assert start['filter_factor'] == pytest.approx(3.787305104197003e-05)
    assert 'predicate_text' not in start and 'predicate_text' not in stop
    assert obfuscate.call_count == int(not oversize)


def test_shared_operator_keeps_edge_estimates_without_an_output_estimate(explain_rows: dict):
    # A shared operator can feed several consumers with different row estimates.
    stream = explain_rows['streams'][1]
    explain_rows['streams'].append({**stream, 'target_id': 1, 'stream_count': 9.0})

    root, fetch, index = execution_plans.build_plan_definition(**explain_rows)['operators']
    assert index['stream_count'] is None
    assert root['inputs'][-1] == {'source_type': 'O', 'source_id': 3, 'stream_count': 9.0}
    assert fetch['inputs'][0] == {'source_type': 'O', 'source_id': 3, 'stream_count': 1.0}
