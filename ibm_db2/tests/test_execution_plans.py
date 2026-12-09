# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from datetime import datetime, timedelta
from threading import Event
from unittest.mock import Mock

import pytest

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.utils.db.query_metrics import ObfuscationResult
from datadog_checks.base.utils.serialization import json
from datadog_checks.ibm_db2 import IbmDb2Check, execution_plans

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


@pytest.fixture
def collector(instance: dict, monkeypatch: pytest.MonkeyPatch) -> execution_plans.ExecutionPlanCollector:
    monkeypatch.setattr(execution_plans, 'monotonic', Mock(return_value=1000.0))
    config = {**instance, 'dbm': True, 'execution_plans': {'enabled': True}, 'service': 'orders-db'}
    check = IbmDb2Check('ibm_db2', {}, [config])
    return check._query_metrics._execution_plans


def _section(number: int, elapsed: int, planid: int | None = -1) -> tuple[dict, ObfuscationResult]:
    row = {
        'time': elapsed,
        'planid': planid,
        'member': 0,
        'executable_id': number.to_bytes(2).hex(),
        'insert_timestamp': datetime(2026, 1, 1) + timedelta(seconds=number),
    }
    statement = ObfuscationResult(
        'SELECT ID FROM APP.ITEMS WHERE ID = ?', 'ddb2', ['ITEMS'], ['SELECT'], ['test-canary']
    )
    return row, statement


def test_plan_event_and_rate_limit(
    collector: execution_plans.ExecutionPlanCollector, aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch
):
    definition = {'operators': [{'operator_id': 1, 'operator_type': 'RETURN'}]}
    loads = iter((execution_plans.PlanReadError('EXPLAIN_OPERATOR'), definition, definition))
    load_plan = Mock(side_effect=lambda *args: next(loads))
    monkeypatch.setattr(collector, '_load_plan', load_plan)
    first = _section(1, 5)
    second = _section(2, 100)
    third = _section(3, 10)

    collector.collect([first, second], 1010, Event())
    assert not aggregator.get_event_platform_events('dbm-samples')
    load_plan.assert_called_once_with(second[0]['executable_id'], 0)
    # A failed representative does not use the pair's slot.
    collector.collect([third], 1010, Event())
    collector.collect([first], 1010, Event())
    (event,) = aggregator.get_event_platform_events('dbm-samples')
    check = collector._check
    assert event == {
        'host': check.reported_hostname,
        'database_instance': check.database_identifier,
        'ddagentversion': check.agent_version,
        'ddsource': 'ibm_db2',
        'ddtags': ','.join(check.tag_manager.get_tags(include_internal=False)),
        'timestamp': event['timestamp'],
        'dbm_type': 'plan',
        'cloud_metadata': {},
        'ibm_db2_version': check.dbms_version,
        'service': 'orders-db',
        'db': {
            'instance': check._config.db,
            'plan': {'definition': definition, 'signature': 'ffffffffffffffff', 'collection_errors': None},
            'statement': third[1].obfuscated_query,
            'query_signature': third[1].query_signature,
            'metadata': {'tables': ['ITEMS'], 'commands': ['SELECT'], 'comments': []},
        },
        'ibm_db2': {'member': 0, 'executable_id': third[0]['executable_id'], 'planid': -1},
    }
    execution_plans.monotonic.return_value = 1899.9
    collector.collect([first], 2000, Event())
    assert load_plan.call_count == 2
    execution_plans.monotonic.return_value = 1900.0
    collector.collect([first], 2000, Event())
    assert load_plan.call_count == 3
    assert len(aggregator.get_event_platform_events('dbm-samples')) == 2


def test_plan_collection_checks_deadline_between_explains(
    collector: execution_plans.ExecutionPlanCollector, aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch
):
    def load_plan(executable_id: str, member: int) -> dict:
        execution_plans.monotonic.return_value = 1010.0
        return {'operators': [{'operator_type': 'TBSCAN'}]}

    explain = Mock(side_effect=load_plan)
    monkeypatch.setattr(collector, '_load_plan', explain)
    cheap = _section(1, 1, 100)
    expensive = _section(2, 50, 200)
    collector.collect([cheap, expensive], 1010, Event())
    explain.assert_called_once_with(expensive[0]['executable_id'], 0)
    aggregator.assert_metric('dd.ibm_db2.statement_metrics.deadline_exceeded', value=1)
    execution_plans.monotonic.return_value = 1011.0
    collector.collect([cheap], 1020, Event())
    assert explain.call_count == 2


@pytest.mark.parametrize('code', [-204, -219, -440, -551, -1773, -20501, -9999])
def test_plan_error_retry(
    collector: execution_plans.ExecutionPlanCollector,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: int,
):
    error = execution_plans.PlanReadError('SYSPROC.EXPLAIN_FROM_SECTION', Exception(f'SQLCODE={code}'))
    load = Mock(return_value=error)
    monkeypatch.setattr(collector, '_load_plan', load)
    first = _section(1, 50)
    second = _section(2, 50)
    cancel = Event()
    collector.collect([first], 1100, cancel)
    collector.collect([first], 1100, cancel)
    collector.collect([second], 1100, cancel)
    if code in {-204, -219, -440, -551, -1773}:
        assert load.call_count == 1
        assert sum(f'SQLCODE={code}' in record.message for record in caplog.records) == 1
        execution_plans.monotonic.return_value += 300
        collector.collect([first], 1400, cancel)
        assert sum(f'SQLCODE={code}' in record.message for record in caplog.records) == 2
    else:
        assert load.call_count == 2
        assert not caplog.records
        execution_plans.monotonic.return_value += 300
        collector.collect([first], 1400, cancel)
        assert load.call_count == 2


def test_oversize_plan_drops_encoded_event(
    collector: execution_plans.ExecutionPlanCollector, aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch
):
    large = {'predicate_text': 'é' * (execution_plans.MAX_PLAN_EVENT_BYTES // 2)}
    monkeypatch.setattr(collector, '_load_plan', Mock(return_value=large))
    collector.collect([_section(1, 50)], 1010, Event())
    assert not aggregator.get_event_platform_events('dbm-samples')
    aggregator.assert_metric(
        'dd.ibm_db2.statement_metrics.error',
        value=1,
        tags=collector._check.debug_stats_kwargs(tags=['error:plan-too-large'])['tags'],
    )


def test_supported_agent_obfuscates_plan(instance: dict, aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch):
    def obfuscate(plan: str) -> str | bytes:
        definition = json.loads(plan)
        definition['predicate_text'] = '( Q1.C1 = ? )'
        return json.dumps(definition)

    agent = Mock(side_effect=obfuscate)
    monkeypatch.setattr(execution_plans.datadog_agent, 'obfuscate_sql_exec_plan', agent)
    config = {**instance, 'dbm': True, 'execution_plans': {'enabled': True}}
    check = IbmDb2Check('ibm_db2', {}, [config])
    collector = check._query_metrics._execution_plans
    monkeypatch.setattr(collector, '_load_plan', Mock(return_value={'operator_type': 'TBSCAN'}))
    collector.collect([_section(1, 50)], execution_plans.monotonic() + 10, Event())
    (event,) = aggregator.get_event_platform_events('dbm-samples')
    assert event['db']['plan']['definition'] == {'operator_type': 'TBSCAN', 'predicate_text': '( Q1.C1 = ? )'}
    assert agent.call_count == 2


@pytest.mark.parametrize(('dbm', 'plans', 'metrics'), [(False, True, True), (True, False, True), (True, True, False)])
def test_execution_plan_collection_requires_opt_in(
    instance: dict, caplog: pytest.LogCaptureFixture, dbm: bool, plans: bool, metrics: bool
):
    check = IbmDb2Check(
        'ibm_db2',
        {},
        [{**instance, 'dbm': dbm, 'execution_plans': {'enabled': plans}, 'query_metrics': {'enabled': metrics}}],
    )
    if dbm:
        assert check._query_metrics._execution_plans is None
    assert ('Db2 execution plans require query metrics' in caplog.text) == (plans and not metrics)
