# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from unittest.mock import Mock

import pytest

from datadog_checks.base.utils.db.query_metrics import ObfuscationResult
from datadog_checks.base.utils.serialization import json
from datadog_checks.ibm_db2 import execution_plans

pytestmark = pytest.mark.unit


@pytest.fixture
def explain_rows() -> dict:
    return {
        'instance': {'queryopt': 5, 'isolation': 'CS'},
        'statement': {'explain_level': 'S', 'total_cost': 13.62},
        'operators': [
            {'operator_id': 1, 'operator_type': 'RETURN', 'total_cost': 13.62, 'first_row_cost': 13.62},
            {'operator_id': 2, 'operator_type': 'IXSCAN', 'total_cost': 13.61, 'first_row_cost': 6.81},
        ],
        'streams': [
            {'source_type': 'O', 'source_id': 2, 'target_type': 'O', 'target_id': 1, 'stream_count': 1.0},
            {
                'source_type': 'D',
                'source_id': -1,
                'target_type': 'O',
                'target_id': 2,
                'object_schema': 'APP',
                'object_name': 'ITEMS_IDX',
                'stream_count': 10000.0,
            },
        ],
        'arguments': [
            {'operator_id': 2, 'argument_type': 'SCANDIR ', 'argument_value': 'FORWARD'},
            {'operator_id': 2, 'argument_type': 'RMTQTXT', 'argument_value': 'synthetic-canary'},
        ],
        'predicates': [
            {
                'operator_id': 2,
                'how_applied': 'START',
                'relop_type': 'EQ',
                'filter_factor': 0.0001,
                'predicate_text': "(Q1.SKU = 'synthetic-canary') /* 'synthetic-canary' */",
            },
        ],
        'objects': [
            {
                'object_schema': 'APP',
                'object_name': 'ITEMS_IDX',
                'object_type': 'IX',
                'row_count': 10000,
                'statistics_time': None,
            },
        ],
    }


def test_plan_definition_preserves_graph_without_raw_explain_text(explain_rows: dict, monkeypatch: pytest.MonkeyPatch):
    obfuscated = ObfuscationResult('( Q1.SKU = ? )', 'unused', [], [], ['synthetic-canary'])
    obfuscate = Mock(return_value=obfuscated)
    monkeypatch.setattr(execution_plans, 'obfuscate_statement', obfuscate)

    plan = execution_plans.build_plan_definition(**explain_rows)

    root, index = plan['operators']
    assert (plan['explain_level'], plan['queryopt'], plan['isolation'], plan['total_cost']) == ('S', 5, 'CS', 13.62)
    assert root['inputs'] == [{'source_type': 'O', 'source_id': 2, 'stream_count': 1.0}]
    assert root['stream_count'] == index['stream_count'] == 1.0
    assert (index['total_cost'], index['first_row_cost']) == (13.61, 6.81)
    assert index['inputs'] == [
        {'source_type': 'D', 'object_schema': 'APP', 'object_name': 'ITEMS_IDX', 'stream_count': 10000.0}
    ]
    assert index['arguments'] == [{'argument_type': 'SCANDIR', 'argument_value': 'FORWARD'}]
    assert index['predicates'] == [
        {'how_applied': 'START', 'relop_type': 'EQ', 'filter_factor': 0.0001, 'predicate_text': '( Q1.SKU = ? )'}
    ]
    assert plan['objects'] == explain_rows['objects']
    assert 'synthetic-canary' not in str(json.dumps(plan))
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

    assert plan['operators'][1]['predicates'] == [{'how_applied': 'START', 'relop_type': 'EQ', 'filter_factor': 0.0001}]
    assert obfuscate.call_count == int(not oversize)


@pytest.mark.parametrize(
    ('response', 'supported'),
    [
        ({'operator_type': 'TBSCAN', 'predicate_text': '( Q1.C1 = ? )'}, True),
        ({'operator_type': 'TBSCAN', 'predicate_text': '?'}, False),
        ({'operator_type': '?', 'predicate_text': '( Q1.C1 = ? )'}, False),
        ({'operator_type': 'TBSCAN', 'predicate_text': 'dd-probe ?'}, False),
        (None, False),
    ],
)
def test_agent_plan_obfuscation_probe(monkeypatch: pytest.MonkeyPatch, response: dict | None, supported: bool):
    monkeypatch.setattr(
        execution_plans.datadog_agent,
        'obfuscate_sql_exec_plan',
        Mock(return_value=json.dumps(response), side_effect=ValueError if response is None else None),
    )
    assert execution_plans.agent_supports_db2_plans() is supported


def test_agent_plan_obfuscator_stub_is_unsupported():
    assert not execution_plans.agent_supports_db2_plans()
