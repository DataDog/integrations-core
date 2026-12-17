# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import ANY, Mock

import pytest

from datadog_checks.base.agent import datadog_agent
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.utils.db.query_metrics import ObfuscationResult
from datadog_checks.base.utils.serialization import json
from datadog_checks.ibm_db2 import IbmDb2Check, execution_plans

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


@pytest.fixture
def collector(
    instance: dict, monkeypatch: pytest.MonkeyPatch, supported_plan_agent: None
) -> execution_plans.ExecutionPlanCollector:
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
    load_plan = Mock(side_effect=[execution_plans.PlanReadError('EXPLAIN_OPERATOR'), definition, definition])
    monkeypatch.setattr(collector, '_load_plan', load_plan)
    first = _section(1, 5)
    second = _section(2, 100)
    third = _section(3, 10)

    collector.collect([first, second], 1010, Event())
    assert not aggregator.get_event_platform_events('dbm-samples')
    load_plan.assert_called_once_with(second[0]['executable_id'], 0, ANY)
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
    def load_plan(*args: object) -> dict:
        execution_plans.monotonic.return_value = 1010.0
        return {'operators': [{'operator_type': 'TBSCAN'}]}

    explain = Mock(side_effect=load_plan)
    monkeypatch.setattr(collector, '_load_plan', explain)
    cheap = _section(1, 1, 100)
    expensive = _section(2, 50, 200)
    collector.collect([cheap, expensive], 1010, Event())
    explain.assert_called_once_with(expensive[0]['executable_id'], 0, ANY)
    assert not aggregator.get_event_platform_events('dbm-samples')
    aggregator.assert_metric('dd.ibm_db2.statement_metrics.deadline_exceeded', value=1)
    execution_plans.monotonic.return_value = 1011.0
    collector.collect([cheap], 1020, Event())
    assert explain.call_count == 2


@pytest.mark.parametrize('code', [-204, -206, -219, -220, -440, -551, -1184, -1773, -20501, -9999])
def test_plan_error_retry(
    collector: execution_plans.ExecutionPlanCollector,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: int,
):
    error = execution_plans.PlanReadError('SYSPROC.EXPLAIN_FROM_SECTION', Exception(f'SQLCODE={code}'))
    load = Mock(side_effect=error)
    monkeypatch.setattr(collector, '_load_plan', load)
    first = _section(1, 50)
    second = _section(2, 50)
    cancel = Event()
    collector.collect([first], 1100, cancel)
    collector.collect([first], 1100, cancel)
    collector.collect([second], 1100, cancel)
    if code in {-204, -206, -219, -220, -440, -551, -1184, -1773}:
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


@pytest.mark.parametrize('failure_kind', ['result-bytes', 'read-rows', 'timeout', 'unexpected'])
def test_plan_retries_short_section_failures(
    collector: execution_plans.ExecutionPlanCollector,
    aggregator: AggregatorStub,
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: str,
):
    # Rejected sections should neither take the next run's budget nor disappear for a day.
    failures = {
        'result-bytes': ({'predicate_text': 'é' * (execution_plans.MAX_PLAN_EVENT_BYTES // 2)}, 'plan-too-large'),
        'read-rows': (execution_plans.PlanTooLarge(), 'plan-too-large'),
        'timeout': (execution_plans.PlanReadError('EXPLAIN_OPERATOR', RuntimeError('SQLCODE=-952')), 'load-plan--952'),
        'unexpected': (RuntimeError('unexpected plan failure'), 'load-plan-unknown'),
    }
    failure, error = failures[failure_kind]
    small = {'operators': [{'operator_type': 'TBSCAN'}]}
    load = Mock(side_effect=[failure, small, small])
    monkeypatch.setattr(collector, '_load_plan', load)
    first = _section(1, 50)
    second = _section(2, 10, planid=2)

    collector.collect([first], 1010, Event())
    assert not aggregator.get_event_platform_events('dbm-samples')
    aggregator.assert_metric(
        'dd.ibm_db2.statement_metrics.error',
        value=1,
        tags=collector._check.debug_stats_kwargs(tags=[f'error:{error}'])['tags'],
    )

    execution_plans.monotonic.return_value = 1299
    collector.collect([first, second], 1310, Event())
    assert load.call_args.args == (second[0]['executable_id'], 0, ANY)
    assert load.call_count == 2

    execution_plans.monotonic.return_value = 1300
    collector.collect([first], 1310, Event())
    assert len(aggregator.get_event_platform_events('dbm-samples')) == 2
    assert load.call_args.args == (first[0]['executable_id'], 0, ANY)


def test_failed_explains_count_against_the_attempt_cap(
    collector: execution_plans.ExecutionPlanCollector, aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch
):
    # A batch of failing sections must leave room for the next metrics run.
    monkeypatch.setattr(execution_plans, 'MAX_PLAN_ATTEMPTS', 2)
    failure = execution_plans.PlanReadError('SYSPROC.EXPLAIN_FROM_SECTION', RuntimeError('SQLCODE=-20501'))
    load = Mock(side_effect=[failure, failure, {'operators': [{'operator_type': 'RETURN'}]}])
    monkeypatch.setattr(collector, '_load_plan', load)
    first, second, third = [_section(index, 100 - index, planid=index) for index in (1, 2, 3)]

    collector.collect([third, second, first], 1100, Event())
    assert [call.args[0] for call in load.call_args_list] == [first[0]['executable_id'], second[0]['executable_id']]
    assert not aggregator.get_event_platform_events('dbm-samples')
    collector.collect([first, second, third], 1100, Event())
    (event,) = aggregator.get_event_platform_events('dbm-samples')
    assert event['ibm_db2']['planid'] == third[0]['planid']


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


@pytest.mark.parametrize(
    ('version', 'supported'), [('7.85.5', False), ('unknown', False), ('7.86.0', True), ('7.100.0', True)]
)
def test_execution_plan_collection_requires_a_supported_agent(
    version: str, supported: bool, instance: dict, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(datadog_agent, 'get_version', lambda: version)
    check = IbmDb2Check('ibm_db2', {}, [{**instance, 'dbm': True, 'execution_plans': {'enabled': True}}])

    assert (check._query_metrics._execution_plans is not None) == supported
    assert ('Db2 execution plans require Datadog Agent 7.86.0 or later' in caplog.text) == (not supported)
