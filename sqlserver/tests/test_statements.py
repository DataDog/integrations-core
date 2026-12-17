# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import unicode_literals

import logging
import math
import os
import re
import time
from collections import namedtuple
from concurrent.futures.thread import ThreadPoolExecutor
from copy import copy, deepcopy
from unittest.mock import ANY

import mock
import pytest
from lxml import etree as ET

from datadog_checks.base.utils.common import to_native_string
from datadog_checks.base.utils.db.sql import compute_sql_signature
from datadog_checks.base.utils.db.utils import DBMAsyncJob, default_json_event_encoding
from datadog_checks.base.utils.serialization import json
from datadog_checks.sqlserver import SQLServer
from datadog_checks.sqlserver.const import (
    ENGINE_EDITION_ENTERPRISE,
    ENGINE_EDITION_EXPRESS,
    ENGINE_EDITION_PERSONAL,
    ENGINE_EDITION_SQL_DATABASE,
    ENGINE_EDITION_STANDARD,
    STATIC_INFO_ENGINE_EDITION,
    STATIC_INFO_SERVERNAME,
    STATIC_INFO_VERSION,
)
from datadog_checks.sqlserver.statements import (
    PLAN_LOOKUP_QUERY,
    SQL_SERVER_QUERY_METRICS_COLUMNS,
    STATEMENT_METRICS_QUERY_AZURE_SQL_DATABASE,
    obfuscate_xml_plan,
)

from .common import CHECK_NAME, OPERATION_TIME_METRIC_NAME
from .utils import CLOSE_TO_ZERO_INTERVAL

try:
    import pyodbc
except ImportError:
    pyodbc = None

SELF_HOSTED_ENGINE_EDITIONS = {
    ENGINE_EDITION_PERSONAL,
    ENGINE_EDITION_STANDARD,
    ENGINE_EDITION_ENTERPRISE,
    ENGINE_EDITION_EXPRESS,
}


@pytest.fixture(autouse=True)
def stop_orphaned_threads():
    # make sure we shut down any orphaned threads and create a new Executor for each test
    DBMAsyncJob.executor.shutdown(wait=True)
    DBMAsyncJob.executor = ThreadPoolExecutor()


@pytest.fixture
def dbm_instance(instance_docker):
    instance_docker['dbm'] = True
    instance_docker['min_collection_interval'] = 1
    instance_docker['procedure_metrics'] = {'enabled': False}
    instance_docker['collect_settings'] = {'enabled': False}
    instance_docker['query_activity'] = {'enabled': False}
    # Set collection_interval close to 0. This is needed if the test runs the check multiple times.
    # This prevents DBMAsync from skipping job executions, as it is designed
    # to not execute jobs more frequently than their collection period.
    instance_docker['query_metrics'] = {
        'enabled': True,
        'run_sync': True,
        'collection_interval': CLOSE_TO_ZERO_INTERVAL,
        # in tests sometimes things can slow down so we don't want this short deadline causing some events
        # to fail to be collected on time
        'enforce_collection_interval_deadline': False,
    }
    return copy(instance_docker)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "expected_columns,available_columns",
    [
        [
            ["execution_count", "total_worker_time"],
            ["execution_count", "total_worker_time"],
        ],
        [
            ["execution_count", "total_worker_time", "some_missing_column"],
            ["execution_count", "total_worker_time"],
        ],
    ],
)
def test_get_available_query_metrics_columns(dbm_instance, expected_columns, available_columns):
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    check.initialize_connection()
    _conn_key_prefix = "dbm-"
    with check.connection.open_managed_default_connection(_conn_key_prefix):
        with check.connection.get_managed_cursor(_conn_key_prefix) as cursor:
            result_available_columns = check.statement_metrics._get_available_query_metrics_columns(
                cursor, expected_columns
            )
            assert result_available_columns == available_columns


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_get_statement_metrics_query_cached(aggregator, dbm_instance, caplog):
    caplog.set_level(logging.DEBUG)
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    check.initialize_connection()
    _conn_key_prefix = "dbm-"
    with check.connection.open_managed_default_connection(_conn_key_prefix):
        with check.connection.get_managed_cursor(_conn_key_prefix) as cursor:
            for _ in range(3):
                query = check.statement_metrics._get_statement_metrics_query_cached(cursor)
                assert query, "query should be non-empty"
    times_columns_loaded = 0
    for r in caplog.records:
        if r.message.startswith("found available sys.dm_exec_query_stats columns"):
            times_columns_loaded += 1
    assert times_columns_loaded == 1, "columns should have been loaded only once"


@pytest.mark.parametrize(
    "engine_edition,disable_secondary_tags,expected_function",
    [
        pytest.param(ENGINE_EDITION_SQL_DATABASE, False, "getutcdate", id="azure_sql_database"),
        pytest.param(ENGINE_EDITION_SQL_DATABASE, True, "getutcdate", id="azure_sql_database_no_aggregates"),
        pytest.param(ENGINE_EDITION_STANDARD, False, "getdate", id="standard"),
        pytest.param(ENGINE_EDITION_STANDARD, True, "getdate", id="standard_no_aggregates"),
    ],
)
def test_statement_metrics_query_time_filter(dbm_instance, engine_edition, disable_secondary_tags, expected_function):
    dbm_instance['query_metrics']['disable_secondary_tags'] = disable_secondary_tags
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    check.static_info_cache[STATIC_INFO_ENGINE_EDITION] = engine_edition
    with mock.patch.object(
        check.statement_metrics, '_get_available_query_metrics_columns', return_value=['execution_count']
    ):
        query = check.statement_metrics._get_statement_metrics_query_cached(mock.MagicMock())
    assert re.search(r"dateadd\(second, -\?, {}\(\)\)".format(expected_function), query)


test_statement_metrics_and_plans_parameterized = (
    "database,query,expected_queries_patterns,param_groups,exe_count,is_encrypted,is_proc,disable_secondary_tags,collect_raw_query_statement,procedure_name",
    [
        [
            "master",
            "EXEC multiQueryProc",
            [
                r"select @total = @total \+ count\(\*\) from sys\.databases where name like '%_'",
                r"select @total = @total \+ count\(\*\) from sys\.sysobjects where type = 'U'",
            ],
            ((),),
            1,
            False,
            True,
            True,
            False,
            "multiqueryproc",
        ],
        [
            "master",
            "EXEC multiQueryProc",
            [
                r"select @total = @total \+ count\(\*\) from sys\.databases where name like '%_'",
                r"select @total = @total \+ count\(\*\) from sys\.sysobjects where type = 'U'",
            ],
            ((),),
            5,
            False,
            True,
            True,
            False,
            "multiqueryproc",
        ],
        [
            "master",
            "EXEC encryptedProc",
            [""],
            ((),),
            5,
            True,
            True,
            True,
            False,
            "encryptedproc",
        ],
        [
            "datadog_test-1",
            "SELECT * FROM ϑings",
            [r"SELECT \* FROM ϑings"],
            ((),),
            1,
            False,
            False,
            False,
            False,
            None,
        ],
        [
            "datadog_test-1",
            "SELECT * FROM ϑings where id = ?",
            [r"SELECT \* FROM ϑings where id = @P1"],
            (
                (1,),
                (2,),
                (3,),
            ),
            1,
            False,
            False,
            False,
            False,
            None,
        ],
        [
            "datadog_test-1",
            "EXEC bobProc",
            [r"SELECT \* FROM ϑings"],
            ((),),
            1,
            False,
            True,
            True,
            False,
            "bobproc",
        ],
        [
            "datadog_test-1",
            "EXEC bobProc",
            [r"SELECT \* FROM ϑings"],
            ((),),
            10,
            False,
            True,
            True,
            False,
            "bobproc",
        ],
        [
            "master",
            "SELECT * FROM [datadog_test-1].dbo.ϑings where id = ?",
            [r"SELECT \* FROM \[datadog_test-1\].dbo.ϑings where id = @P1"],
            (
                (1,),
                (2,),
                (3,),
            ),
            1,
            False,
            False,
            False,
            False,
            None,
        ],
        [
            "datadog_test-1",
            "SELECT * FROM ϑings where id = ? and name = ?",
            [r"SELECT \* FROM ϑings where id = @P1 and name = @P2"],
            (
                (1, "hello"),
                (2, "there"),
                (3, "bill"),
            ),
            1,
            False,
            False,
            False,
            False,
            None,
        ],
        [
            "datadog_test-1",
            "SELECT * FROM ϑings where id = ?",
            [r"SELECT \* FROM ϑings where id = @P1"],
            (
                (1,),
                (2,),
                (3,),
            ),
            1,
            False,
            False,
            True,
            False,
            None,
        ],
        [
            "datadog_test-1",
            "EXEC bobProcParams @P1 = ?, @P2 = ?",
            [
                r"SELECT \* FROM ϑings WHERE id = @P1",
                r"SELECT id FROM ϑings WHERE name = @P2",
            ],
            (
                (1, "foo"),
                (2, "bar"),
            ),
            1,
            False,
            True,
            True,
            False,
            "bobprocparams",
        ],
        [
            "datadog_test-1",
            "EXEC bobProcParams @P1 = ?, @P2 = ?",
            [
                r"SELECT \* FROM ϑings WHERE id = @P1",
                r"SELECT id FROM ϑings WHERE name = @P2",
            ],
            (
                (1, "foo"),
                (2, "bar"),
            ),
            5,
            False,
            True,
            True,
            False,
            "bobprocparams",
        ],
        [
            "datadog_test-1",
            "EXEC bobProcParams @P1 = ?, @P2 = ?",
            [
                r"SELECT \* FROM ϑings WHERE id = @P1",
                r"SELECT id FROM ϑings WHERE name = @P2",
            ],
            (
                (1, "foo"),
                (2, "bar"),
            ),
            5,
            False,
            True,
            True,
            True,
            "bobprocparams",
        ],
    ],
)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(*test_statement_metrics_and_plans_parameterized)
def test_statement_metrics_and_plans(
    aggregator,
    dd_run_check,
    dbm_instance,
    bob_conn,
    database,
    query,
    param_groups,
    exe_count,
    is_encrypted,
    is_proc,
    disable_secondary_tags,
    expected_queries_patterns,
    collect_raw_query_statement,
    procedure_name,
    caplog,
    datadog_agent,
):
    caplog.set_level(logging.INFO)
    if disable_secondary_tags:
        dbm_instance['query_metrics']['disable_secondary_tags'] = True
    dbm_instance['query_activity'] = {'enabled': True, 'collection_interval': 2}
    instance_tags = dbm_instance.get('tags', [])
    expected_instance_tags = set(instance_tags)
    if collect_raw_query_statement:
        dbm_instance["collect_raw_query_statement"] = {"enabled": True}
        expected_instance_tags.add("raw_query_statement:enabled")
    expected_instance_tags.add("database_hostname:stubbed.hostname")
    expected_instance_tags.add("database_instance:stubbed.hostname")
    expected_instance_tags.add("dd.internal.resource:database_instance:stubbed.hostname")
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    def _obfuscate_sql(sql_query, options=None):
        return json.dumps(
            {
                'query': sql_query,
                'metadata': {
                    'tables_csv': 'ϑings',
                    'commands': ['SELECT'],
                    'comments': [],
                    'procedures': [procedure_name] if procedure_name else [],
                },
            }
        )

    # the check must be run three times:
    # 1) set _last_stats_query_time (this needs to happen before the 1st test queries to ensure the query time
    # interval is correct)
    # 2) load the test queries into the StatementMetrics state
    # 3) emit the query metrics based on the diff of current and last state
    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _obfuscate_sql
        dd_run_check(check, cancel=False)
        for _ in range(0, exe_count):
            for params in param_groups:
                bob_conn.execute_with_retries(query, params, database=database)
        dd_run_check(check, cancel=False)
        aggregator.reset()
        for _ in range(0, exe_count):
            for params in param_groups:
                bob_conn.execute_with_retries(query, params, database=database)
        dd_run_check(check, cancel=False)

    _conn_key_prefix = "dbm-"
    with check.connection.open_managed_default_connection(_conn_key_prefix):
        with check.connection.get_managed_cursor(_conn_key_prefix) as cursor:
            available_query_metrics_columns = check.statement_metrics._get_available_query_metrics_columns(
                cursor, SQL_SERVER_QUERY_METRICS_COLUMNS
            )

    expected_instance_tags.add(
        "sqlserver_servername:{}".format(check.static_info_cache[STATIC_INFO_SERVERNAME].lower())
    )
    expected_instance_tags_with_db = expected_instance_tags | {"db:{}".format(database)}

    # dbm-metrics
    dbm_metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(dbm_metrics) == 1, "should have collected exactly one dbm-metrics payload"
    payload = next((n for n in dbm_metrics if n.get('kind') == 'query_metrics'), None)
    # host metadata
    assert payload['sqlserver_version'].startswith("Microsoft SQL Server"), "invalid version"
    assert payload['host'] == "stubbed.hostname", "wrong hostname"
    tags = set(payload['tags'])
    assert tags == expected_instance_tags, "wrong instance tags for dbm-metrics event"
    assert type(payload['min_collection_interval']) in (float, int), "invalid min_collection_interval"
    # metrics rows
    sqlserver_rows = payload.get('sqlserver_rows', [])
    assert sqlserver_rows, "should have collected some sqlserver query metrics rows"
    match_pattern = "(" + ")|(".join(expected_queries_patterns) + ")"
    if is_encrypted:
        matching_rows = [r for r in sqlserver_rows if not r['text']]
    else:
        matching_rows = [r for r in sqlserver_rows if re.match(match_pattern, r['text'], re.IGNORECASE)]
    assert len(matching_rows) == len(expected_queries_patterns), "missing expected matching rows"
    total_execution_count = sum([r['execution_count'] for r in matching_rows])
    assert total_execution_count == len(param_groups) * len(expected_queries_patterns) * exe_count, (
        "wrong execution count"
    )
    for row in matching_rows:
        if is_encrypted:
            # we get NULL text for encrypted statements so we have no calculated query signature
            assert not row['query_signature']
        else:
            assert row['query_signature'], "missing query signature"
        assert 'statement_text' not in row, "statement_text field should not be forwarded"
        assert row['is_encrypted'] == is_encrypted
        if not is_encrypted:
            assert row['is_proc'] == is_proc
        if is_proc and not is_encrypted:
            assert row['procedure_signature'], "missing proc signature"
            assert row['procedure_name'], "missing proc name"
        if disable_secondary_tags:
            assert 'database_name' not in row
        else:
            assert row['database_name'] == database, "incorrect database_name"
        for column in available_query_metrics_columns:
            assert column in row, "missing required metrics column {}".format(column)
            assert type(row[column]) in (float, int), "wrong type for metrics column {}".format(column)
    # all the plan handles / proc sigs should be the same for the same procedure execution
    if is_proc:
        assert all(row['plan_handle'] == matching_rows[0]['plan_handle'] for row in matching_rows)
    if is_proc and not is_encrypted:
        assert all(row['procedure_signature'] == matching_rows[0]['procedure_signature'] for row in matching_rows)
        assert all(row['procedure_name'] == matching_rows[0]['procedure_name'] for row in matching_rows)

    dbm_samples = aggregator.get_event_platform_events("dbm-samples")
    assert dbm_samples, "should have collected at least one sample"

    if is_encrypted:
        matching_samples = [s for s in dbm_samples if not s['db']['statement']]
    else:
        matching_samples = [s for s in dbm_samples if re.search(match_pattern, s['db']['statement'], re.IGNORECASE)]

    assert matching_samples, "should have collected some matching samples"

    # validate common host fields
    for event in matching_samples:
        assert event['host'] == "stubbed.hostname", "wrong hostname"
        assert event['ddsource'] == "sqlserver", "wrong source"
        assert event['ddagentversion'], "missing ddagentversion"
        if disable_secondary_tags:
            assert set(event['ddtags'].split(',')) == expected_instance_tags, "wrong instance tags for plan event"
        else:
            assert set(event['ddtags'].split(',')) == expected_instance_tags_with_db, (
                "wrong instance tags for plan event"
            )

    plan_events = [s for s in matching_samples if s['dbm_type'] == "plan"]
    # plan sampling should limit the number of plans we collect per query/ proc
    # to one, despite changing parameters or mult queries in a single proc
    assert len(plan_events) == 1, "should have collected exactly one plan event"

    for event in plan_events:
        if is_encrypted:
            assert not event['db']['plan']['definition']
            assert event['sqlserver']['is_plan_encrypted']
            assert event['sqlserver']['is_statement_encrypted']
        elif is_proc:
            assert event['db']['procedure_signature'], "missing proc signature"
            assert event['db']['procedure_name'], "missing proc name"
            assert not event['db']['query_signature'], "procedure plans should not have query_signature field set"
        else:
            assert event['db']['plan']['definition'], "event plan definition missing"
            parsed_plan = ET.fromstring(event['db']['plan']['definition'])
            assert parsed_plan.tag.endswith("ShowPlanXML"), "plan does not match expected structure"
            assert not event['sqlserver']['is_plan_encrypted']
            assert not event['sqlserver']['is_statement_encrypted']

    if collect_raw_query_statement:
        raw_plan_events = [s for s in matching_samples if s['dbm_type'] == "rqp"]
        # raw plan events should be one to one with the plan events
        assert len(raw_plan_events) == 1, "should have collected exactly one raw plan event"
        plan_event = plan_events[0]
        for event in raw_plan_events:
            if is_encrypted:
                assert not event['db']['plan']['definition']
                assert event['sqlserver']['is_plan_encrypted']
                assert event['sqlserver']['is_statement_encrypted']
            elif is_proc:
                assert event['db']['procedure_signature'], "missing proc signature"
                assert event['db']['procedure_name'], "missing proc name"
                assert not event['db']['query_signature'], "procedure plans should not have query_signature field set"
            else:
                assert event['db']['plan']['definition'], "event plan definition missing"
                assert event['db']['plan']['raw_signature'], "event plan raw signature missing"
                assert event['db']['plan']['raw_signature'] == plan_event['db']['plan']['raw_signature'], (
                    "raw plan event and plan event should share the raw signature"
                )
                assert event['db']['plan']['raw_signature'] != event['sqlserver']['query_plan_hash'], (
                    "raw signature should hash the raw plan, not identify the plan shape"
                )
                parsed_plan = ET.fromstring(event['db']['plan']['definition'])
                assert parsed_plan.tag.endswith("ShowPlanXML"), "plan does not match expected structure"
                assert not event['sqlserver']['is_plan_encrypted']
                assert not event['sqlserver']['is_statement_encrypted']

    fqt_events = [s for s in matching_samples if s['dbm_type'] == "fqt"]
    assert len(fqt_events) == len(expected_queries_patterns), (
        "should have collected an FQT event per unique query signature"
    )

    # internal debug metrics
    aggregator.assert_metric(
        OPERATION_TIME_METRIC_NAME,
        tags=['agent_hostname:stubbed.hostname', 'operation:collect_statement_metrics_and_plans']
        + _expected_dbm_instance_tags(check),
    )


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "database,query,expected_queries_patterns,",
    [
        [
            "master",
            "EXEC multiQueryProc",
            [
                r"select @total = @total \+ count\(\*\) from sys\.databases where name like '%_'",
                r"select @total = @total \+ count\(\*\) from sys\.sysobjects where type = 'U'",
            ],
        ]
    ],
)
def test_statement_metrics_limit(
    aggregator, dd_run_check, dbm_instance, bob_conn, database, query, expected_queries_patterns
):
    dbm_instance['query_metrics']['max_queries'] = 5
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    # the check must be run three times:
    # 1) set _last_stats_query_time (this needs to happen before the 1st test queries to ensure the query time
    # interval is correct)
    # 2) load the test queries into the StatementMetrics state
    # 3) emit the query metrics based on the diff of current and last state
    dd_run_check(check)
    bob_conn.execute_with_retries(query, (), database=database)
    dd_run_check(check)
    aggregator.reset()
    bob_conn.execute_with_retries(query, (), database=database)
    dd_run_check(check)

    # dbm-metrics
    dbm_metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(dbm_metrics) == 1, "should have collected exactly one dbm-metrics payload"
    payload = next((n for n in dbm_metrics if n.get('kind') == 'query_metrics'), None)
    # metrics rows
    sqlserver_rows = payload.get('sqlserver_rows', [])
    assert sqlserver_rows, "should have collected some sqlserver query metrics rows"
    assert len(sqlserver_rows) == dbm_instance['query_metrics']['max_queries']

    # check that it's sorted
    assert sqlserver_rows == sorted(sqlserver_rows, key=lambda i: i['total_elapsed_time'], reverse=True)


@pytest.mark.flaky
@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "metadata,expected_metadata_payload",
    [
        (
            {'tables_csv': 'sys.databases', 'commands': ['SELECT'], 'comments': ["/* service='datadog-agent' */"]},
            {'tables': ['sys.databases'], 'commands': ['SELECT'], 'comments': ["/* service='datadog-agent' */"]},
        ),
        (
            {'tables_csv': '', 'commands': None, 'comments': []},
            # The batch text contains the Agent comment, so recovery adds it when the obfuscator omits it.
            {'tables': None, 'commands': None, 'comments': ["/* service='datadog-agent' */"]},
        ),
    ],
)
def test_statement_metadata(
    aggregator, dd_run_check, dbm_instance, bob_conn, datadog_agent, metadata, expected_metadata_payload
):
    # The near-zero collection_interval produces a ~1s lookback window (math.ceil(~0 * 2) = 1).
    # Set an explicit lookback_window so the test query isn't missed when the check's preliminary
    # steps take longer than 1 second (e.g. on SQL Server 2025).
    dbm_instance['query_metrics']['lookback_window'] = 60
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    query = "select * from sys.databases /* service='datadog-agent' */"
    query_signature = '6d1d070f9b6c5647'

    def _run_query():
        bob_conn.execute_with_retries(query)

    def _obfuscate_sql(sql_query, options=None):
        return json.dumps({'query': sql_query, 'metadata': metadata})

    # Execute the query with the mocked obfuscate_sql. The result should produce an event payload with the metadata.
    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _obfuscate_sql
        _run_query()
        dd_run_check(check)
        _run_query()
        dd_run_check(check)

    dbm_samples = aggregator.get_event_platform_events("dbm-samples")
    assert dbm_samples, "should have collected at least one sample"

    matching = [s for s in dbm_samples if s['db']['query_signature'] == query_signature and s['dbm_type'] == 'plan']
    assert len(matching) == 1
    sample = matching[0]
    assert sample['db']['metadata']['tables'] == expected_metadata_payload['tables']
    assert sample['db']['metadata']['commands'] == expected_metadata_payload['commands']
    assert sample['db']['metadata']['comments'] == expected_metadata_payload['comments']

    fqt_samples = [
        s for s in dbm_samples if s.get('dbm_type') == 'fqt' and s['db']['query_signature'] == query_signature
    ]
    assert len(fqt_samples) == 1
    fqt = fqt_samples[0]
    assert fqt['db']['metadata']['tables'] == expected_metadata_payload['tables']
    assert fqt['db']['metadata']['commands'] == expected_metadata_payload['commands']
    assert fqt['db']['metadata']['comments'] == expected_metadata_payload['comments']

    dbm_metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(dbm_metrics) == 1
    metric = dbm_metrics[0]
    matching_metrics = [m for m in metric['sqlserver_rows'] if m['query_signature'] == query_signature]
    assert len(matching_metrics) == 1
    metric = matching_metrics[0]
    assert metric['dd_tables'] == expected_metadata_payload['tables']
    assert metric['dd_commands'] == expected_metadata_payload['commands']


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "input_cloud_metadata,output_cloud_metadata",
    [
        ({}, {}),
        (
            {
                'azure': {
                    'deployment_type': 'managed_instance',
                    'name': 'my-instance.abcea3661b20.database.windows.net',
                },
            },
            {
                'azure': {
                    'deployment_type': 'managed_instance',
                    'name': 'my-instance.abcea3661b20.database.windows.net',
                    'aggregate_sql_databases': False,
                },
            },
        ),
        (
            {
                'azure': {
                    'deployment_type': 'managed_instance',
                    'fully_qualified_domain_name': 'my-instance.abcea3661b20.database.windows.net',
                },
            },
            {
                'azure': {
                    'deployment_type': 'managed_instance',
                    'name': 'my-instance.abcea3661b20.database.windows.net',
                    'aggregate_sql_databases': False,
                },
            },
        ),
        (
            {
                'aws': {
                    'instance_endpoint': 'foo.aws.com',
                },
                'azure': {
                    'deployment_type': 'managed_instance',
                    'name': 'my-instance.abcea3661b20.database.windows.net',
                },
            },
            {
                'aws': {
                    'instance_endpoint': 'foo.aws.com',
                },
                'azure': {
                    'deployment_type': 'managed_instance',
                    'name': 'my-instance.abcea3661b20.database.windows.net',
                    'aggregate_sql_databases': False,
                },
            },
        ),
        (
            {
                'gcp': {
                    'project_id': 'foo-project',
                    'instance_id': 'bar',
                    'extra_field': 'included',
                },
            },
            {
                'gcp': {
                    'project_id': 'foo-project',
                    'instance_id': 'bar',
                    'extra_field': 'included',
                },
            },
        ),
    ],
)
def test_statement_cloud_metadata(
    aggregator, dd_run_check, dbm_instance, bob_conn, datadog_agent, input_cloud_metadata, output_cloud_metadata
):
    if input_cloud_metadata:
        for k, v in input_cloud_metadata.items():
            dbm_instance[k] = v
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    query = 'SELECT * FROM ϑings'

    def _run_query():
        bob_conn.execute_with_retries(query, (), database="datadog_test-1")

    # the check must be run three times:
    # 1) set _last_stats_query_time (this needs to happen before the 1st test queries to ensure the query time
    # interval is correct)
    # 2) load the test queries into the StatementMetrics state
    # 3) emit the query metrics based on the diff of current and last state
    _run_query()
    dd_run_check(check)
    _run_query()
    dd_run_check(check)
    aggregator.reset()
    _run_query()
    dd_run_check(check)

    dbm_metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(dbm_metrics) == 1, "should have collected exactly one metrics payload"
    payload = next((n for n in dbm_metrics if n.get('kind') == 'query_metrics'), None)
    # host metadata
    assert payload['sqlserver_version'].startswith("Microsoft SQL Server"), "invalid version"
    assert payload['host'] == "stubbed.hostname", "wrong hostname"
    # cloud metadata
    assert payload['cloud_metadata'] == output_cloud_metadata, "wrong cloud_metadata"
    # test that we're reading the edition out of the db instance. Note that this edition is what
    # is running in our test docker containers, so it's not expected to match the test cloud metadata
    assert payload['sqlserver_engine_edition'] in SELF_HOSTED_ENGINE_EDITIONS, "wrong edition"


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "reported_hostname,expected_hostname",
    [
        (None, 'stubbed.hostname'),
        ('override.hostname', 'override.hostname'),
    ],
)
def test_statement_reported_hostname(
    aggregator, dd_run_check, dbm_instance, bob_conn, datadog_agent, reported_hostname, expected_hostname
):
    dbm_instance['reported_hostname'] = reported_hostname
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    dd_run_check(check)
    dd_run_check(check)

    samples = aggregator.get_event_platform_events("dbm-samples")
    assert samples, "should have collected at least one sample"
    assert samples[0]['host'] == expected_hostname

    fqt_samples = [s for s in samples if s.get('dbm_type') == 'fqt']
    assert fqt_samples, "should have collected at least one fqt sample"
    assert fqt_samples[0]['host'] == expected_hostname

    metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert metrics, "should have collected metrics"
    assert metrics[0]['host'] == expected_hostname


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_statement_basic_metrics_query(datadog_conn_docker, dbm_instance):
    now = time.time()
    test_query = "select * from sys.databases"

    # run this test query to guarantee there's at least one application query in the query plan cache
    with datadog_conn_docker.cursor() as cursor:
        cursor.execute(test_query)
        cursor.fetchall()

    # load statement_metrics_query
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    check.initialize_connection()
    _conn_key_prefix = "dbm-"
    with check.connection.open_managed_default_connection(_conn_key_prefix):
        with check.connection.get_managed_cursor(_conn_key_prefix) as cursor:
            statement_metrics_query = check.statement_metrics._get_statement_metrics_query_cached(cursor)

    # this test ensures that we're able to run the basic STATEMENT_METRICS_QUERY without error
    # the dm_exec_plan_attributes table-valued function used in this query contains a "sql_variant" data type
    # which is not supported by pyodbc, so we need to explicitly cast the field into the type we expect to see
    # without the cast this is expected to fail with
    # pyodbc.ProgrammingError: ('ODBC SQL type -150 is not yet supported.  column-index=77  type=-150', 'HY106')
    with datadog_conn_docker.cursor() as cursor:
        lookback_seconds = math.ceil(time.time() - now) + 60
        params = (lookback_seconds,)
        logging.debug("running statement_metrics_query [%s] %s", statement_metrics_query, params)
        cursor.execute(statement_metrics_query, params)

        columns = [i[0] for i in cursor.description]
        # construct row dicts manually as there's no DictCursor for pyodbc
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        matching = [r for r in rows if r['statement_text'] == test_query]
        assert matching, "the test query should be visible in the query stats, found all rows: {}".format(rows)
        row = matching[0]

        cursor.execute(
            "select count(*) from sys.dm_exec_query_stats where query_hash = ? and query_plan_hash = ?",
            row['query_hash'],
            row['query_plan_hash'],
        )

        assert cursor.fetchall()[0][0] >= 1, "failed to read back the same query stats using the query and plan hash"


XML_PLANS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "xml_plans")


@pytest.mark.parametrize("slow_plans", [True, False])
@pytest.mark.skip(reason="skip to see if this test is why the tests get stuck")
def test_plan_collection_deadline(aggregator, dd_run_check, dbm_instance, slow_plans):
    dbm_instance['query_metrics']['enforce_collection_interval_deadline'] = True

    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    def _mock_slow_load_plan(*_):
        if not slow_plans:
            check.log.debug("_mock_slow_load_plan instant return")
            return
        interval = dbm_instance['query_metrics']['collection_interval']
        check.log.debug("_mock_slow_load_plan sleeping %s seconds", interval)
        time.sleep(interval)

    aggregator.reset()

    with mock.patch.object(check.statement_metrics, '_load_plan', passthrough=True) as mock_obj:
        mock_obj.side_effect = _mock_slow_load_plan
        dd_run_check(check)

    expected_debug_tags = ['agent_hostname:stubbed.hostname'] + _expected_dbm_instance_tags(check)

    if slow_plans:
        aggregator.assert_metric("dd.sqlserver.statements.deadline_exceeded", tags=expected_debug_tags)
    else:
        aggregator.assert_metric("dd.sqlserver.statements.deadline_exceeded", count=0)


def _strip_whitespace(raw_plan):
    tree = ET.fromstring(raw_plan)
    for e in tree.iter():
        if e.text:
            e.text = e.text.strip()
        if e.tail:
            e.tail = e.tail.strip()
    return to_native_string(ET.tostring(tree))


def _load_test_xml_plan(filename):
    with open(os.path.join(XML_PLANS_DIR, filename), 'r') as f:
        return f.read()


def _mock_sql_obfuscate(sql_string, options=None):
    sql_string = re.sub(r"'[^']+'", r"?", sql_string)
    sql_string = re.sub(r"([^@])[0-9]+", r"\1?", sql_string)
    return sql_string


@pytest.mark.parametrize(
    "test_file,obfuscated_file",
    [
        ("test1_raw.xml", "test1_obfuscated.xml"),
        ("test2_raw.xml", "test2_obfuscated.xml"),
        # actual plan: ParameterRuntimeValue holds the parameter value of the captured execution
        ("test3_raw.xml", "test3_obfuscated.xml"),
    ],
)
def test_obfuscate_xml_plan(test_file, obfuscated_file, datadog_agent):
    test_plan = _strip_whitespace(_load_test_xml_plan(test_file))
    expected_result = _strip_whitespace(_load_test_xml_plan(obfuscated_file))

    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _mock_sql_obfuscate
        result = obfuscate_xml_plan(test_plan)
        assert result == expected_result, "incorrect obfuscation"


PORT = 1432


def _expected_dbm_instance_tags(check):
    return check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_async_job_inactive_stop(aggregator, dd_run_check, dbm_instance):
    dbm_instance['query_metrics']['run_sync'] = False
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    dd_run_check(check)
    check.statement_metrics._job_loop_future.result()
    aggregator.assert_metric(
        "dd.sqlserver.async_job.inactive_stop",
        tags=['job:query-metrics'] + _expected_dbm_instance_tags(check),
        hostname='',
    )


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_async_job_cancel_cancel(aggregator, dd_run_check, dbm_instance):
    dbm_instance['query_metrics']['run_sync'] = False
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    dd_run_check(check)
    # cancel() joins the job loop before returning, so the loop has reported its exit by now
    check.cancel()
    aggregator.assert_metric(
        "dd.sqlserver.async_job.cancel",
        tags=_expected_dbm_instance_tags(check) + ['job:query-metrics'],
    )


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "database,query,",
    [
        [
            "master",
            "EXEC conditionalPlanTest @Switch = 1",
        ]
    ],
)
def test_statement_conditional_stored_procedure_with_temp_table(
    aggregator, dd_run_check, dbm_instance, bob_conn, database, query
):
    # This test covers a very special case where a stored procedure has a conditional branch
    # and uses temp tables. The plan will be NULL if there are any statements involving temp tables that
    # have not been executed. We simulate the case by running the stored procedure with a parameter that
    # only executes the first branch of the conditional. The second branch will not be executed and the
    # plan will be NULL. That being said, ALL executed statements in the stored procedure will have NULL plan.
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    dd_run_check(check)
    bob_conn.execute_with_retries(query, (), database=database)
    dd_run_check(check)
    aggregator.reset()
    bob_conn.execute_with_retries(query, (), database=database)
    dd_run_check(check)

    # dbm-metrics
    dbm_metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(dbm_metrics) == 1, "should have collected exactly one dbm-metrics payload"
    payload = dbm_metrics[0]
    # metrics rows
    sqlserver_rows = payload.get('sqlserver_rows', [])
    assert sqlserver_rows, "should have collected some sqlserver query metrics rows"

    dbm_samples = aggregator.get_event_platform_events("dbm-samples")
    assert dbm_samples, "should have collected at least one sample"

    matched_events = [s for s in dbm_samples if s['dbm_type'] == "plan" and "#Ids" in s['db']['statement']]
    assert not matched_events, "should not have collected plan event because there is no plan definition"


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "stored_procedure_characters_limit",
    [
        500,
        1000,
        2000,
    ],
)
def test_statement_stored_procedure_characters_limit(
    aggregator, datadog_agent, dd_run_check, dbm_instance, bob_conn, stored_procedure_characters_limit
):
    dbm_instance['stored_procedure_characters_limit'] = stored_procedure_characters_limit
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    query = "EXEC procedureWithLargeCommment;"

    def _obfuscate_sql(sql_query, options=None):
        if "PROCEDURE procedureWithLargeCommment" in sql_query and len(sql_query) >= stored_procedure_characters_limit:
            raise Exception('failed to obfuscate')
        return json.dumps(
            {
                'query': sql_query,
                'metadata': {
                    'tables_csv': 'ϑings',
                    'commands': ['SELECT'],
                    'comments': [],
                },
            }
        )

    # Execute the query with the mocked obfuscate_sql. The result should produce an event payload with the metadata.
    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _obfuscate_sql
        dd_run_check(check)
        bob_conn.execute_with_retries(query, (), database="datadog_test-1")
        dd_run_check(check)
        aggregator.reset()
        bob_conn.execute_with_retries(query, (), database="datadog_test-1")
        dd_run_check(check)

    # dbm-metrics
    dbm_metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(dbm_metrics) == 1, "should have collected exactly one dbm-metrics payload"
    payload = dbm_metrics[0]
    # metrics rows
    sqlserver_rows = payload.get('sqlserver_rows', [])
    assert sqlserver_rows, "should have collected some sqlserver query metrics rows"

    matched_rows = [s for s in sqlserver_rows if s.get("procedure_name") == "dbo.procedurewithlargecommment"]
    if stored_procedure_characters_limit > 500:
        assert matched_rows, "should have collected the metric row with expected procedure name"
        assert "procedure_signature" in matched_rows[0]


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_statement_with_embedded_characters(aggregator, datadog_agent, dd_run_check, dbm_instance, bob_conn):
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    query = "EXEC nullCharTest;"

    def _obfuscate_sql(sql_query, options=None):
        return json.dumps(
            {
                'query': sql_query,
                'metadata': {
                    'tables_csv': 'ϑings',
                    'commands': ['SELECT'],
                    'comments': [],
                },
            }
        )

    # Execute the query with the mocked obfuscate_sql. The result should produce an event payload with the metadata.
    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _obfuscate_sql
        dd_run_check(check)
        bob_conn.execute_with_retries(query, (), database="datadog_test-1")
        dd_run_check(check)
        aggregator.reset()
        bob_conn.execute_with_retries(query, (), database="datadog_test-1")
        dd_run_check(check)

    # dbm-metrics
    dbm_metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(dbm_metrics) == 1, "should have collected exactly one dbm-metrics payload"
    payload = dbm_metrics[0]
    # metrics rows
    sqlserver_rows = payload.get('sqlserver_rows', [])
    assert sqlserver_rows, "should have collected some sqlserver query metrics rows"

    matched_rows = [s for s in sqlserver_rows if s.get("procedure_name") == "dbo.nullchartest"]
    assert matched_rows, "should have collected the metric row with expected procedure name"
    assert "text" in matched_rows[0]
    assert "\x00" not in matched_rows[0]["text"]


def _mock_database_list():
    Row = namedtuple('Row', 'name')
    fetchall_results = [
        Row('master'),
        Row('tempdb'),
        Row('msdb'),
        Row('AdventureWorks2017'),
        Row('CaseSensitive2018'),
        Row('Fancy2020db'),
    ]
    mock_cursor = mock.MagicMock()
    mock_cursor.fetchall.return_value = iter(fetchall_results)
    # check excluded overrides included
    mock_cursor.fetchall.return_value = iter(fetchall_results)
    return fetchall_results, mock_cursor


def _plan_row(signature: str, plan_handle: str | None = None) -> dict[str, object]:
    return {
        'query_signature': signature,
        'query_hash': f'query-hash-{signature}',
        'query_plan_hash': f'plan-hash-{signature}',
        'plan_handle': plan_handle or f'plan-handle-{signature}',
        'text': 'SELECT 1',
        'dd_tables': [],
        'dd_commands': ['SELECT'],
        'dd_comments': [],
        'database_name': 'master',
        'is_proc': plan_handle is not None,
        'is_encrypted': False,
        'procedure_signature': None,
        'procedure_name': None,
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    'query_metrics, expected_lookback',
    [
        ({'collection_interval': 3}, 6),
        ({'lookback_window': 86400}, 86400),
    ],
    ids=['multiplier', 'explicit-window'],
)
def test_metrics_lookback_window(instance_docker, query_metrics, expected_lookback):
    instance_docker['dbm'] = True
    instance_docker['query_metrics'] = query_metrics
    check = SQLServer(CHECK_NAME, {}, [instance_docker])
    _, mock_cursor = _mock_database_list()

    check.statement_metrics._load_raw_query_metrics_rows(mock_cursor)
    mock_cursor.execute.assert_called_with(ANY, (expected_lookback,))


@pytest.mark.unit
@pytest.mark.parametrize(
    "procedure_name,sproc_object_id,expected_is_proc,expected_procedure_name",
    [
        pytest.param(
            None,
            12345,
            True,
            "myproc",
            id="no_procedure_name_with_sproc_object_id_extracts_from_metadata",
        ),
        pytest.param(
            "myproc",
            12345,
            True,
            "dbo.myproc",
            id="procedure_name_present_with_sproc_object_id_uses_original",
        ),
        pytest.param(
            None,
            None,
            False,
            None,
            id="no_procedure_name_no_sproc_object_id_not_a_proc",
        ),
        pytest.param(
            None,
            0,
            False,
            None,
            id="no_procedure_name_zero_sproc_object_id_not_a_proc",
        ),
    ],
)
def test_normalize_queries_procedure_name_fallback(
    instance_docker, datadog_agent, procedure_name, sproc_object_id, expected_is_proc, expected_procedure_name
):
    """Test that _normalize_queries extracts procedure_name from obfuscator metadata
    when OBJECT_NAME() returns NULL (procedure_name is None) but sproc_object_id is set,
    which happens when the monitoring user lacks CONNECT on the user database."""
    instance_docker['dbm'] = True
    instance_docker['query_metrics'] = {'enabled': True, 'run_sync': True, 'collection_interval': 0.1}
    check = SQLServer(CHECK_NAME, {}, [instance_docker])

    statement_text = "SELECT * FROM ϑings WHERE id = @P1"
    procedure_text = "CREATE PROCEDURE dbo.myProc AS BEGIN SELECT * FROM ϑings WHERE id = @P1 END;"

    def _obfuscate_sql(sql_query, options=None):
        return json.dumps(
            {
                'query': sql_query,
                'metadata': {
                    'tables_csv': 'ϑings',
                    'commands': ['SELECT'],
                    'comments': [],
                    'procedures': ['myProc'],
                },
            }
        )

    row = {
        'statement_text': statement_text,
        'text': procedure_text,
        'procedure_name': procedure_name,
        'schema_name': 'dbo' if procedure_name else None,
        'sproc_object_id': sproc_object_id,
        'query_hash': b'\x01\x02\x03\x04',
        'query_plan_hash': b'\x05\x06\x07\x08',
        'plan_handle': b'\x09\x0a\x0b\x0c',
        'execution_count': 1,
        'total_worker_time': 100,
    }

    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _obfuscate_sql
        result = check.statement_metrics._normalize_queries([row])

    assert len(result) == 1
    result_row = result[0]
    assert result_row['is_proc'] is expected_is_proc
    if expected_procedure_name:
        assert result_row['procedure_name'] == expected_procedure_name
    else:
        assert not result_row.get('procedure_name')

    if expected_is_proc:
        assert result_row.get('procedure_signature'), "should have a procedure signature"
        assert result_row.get('procedure_text'), "should have obfuscated procedure text"
    else:
        assert not result_row.get('procedure_signature')
        assert not result_row.get('procedure_text')
    assert mock_agent.call_count == (2 if expected_is_proc else 1)


@pytest.mark.unit
def test_normalize_queries_recovers_leading_comment_for_non_proc_statement(instance_docker, datadog_agent):
    instance_docker['dbm'] = True
    instance_docker['query_metrics'] = {'enabled': True, 'run_sync': True}
    check = SQLServer(CHECK_NAME, {}, [instance_docker])

    comment = "/*dddbs='orders-service',dde='prod'*/"
    statement_text = "SELECT * FROM orders WHERE customer_id = @P1"
    row = {
        'statement_text': statement_text,
        'text': f"(@P1 int){comment} {statement_text}",
        'procedure_name': None,
        'schema_name': None,
        'sproc_object_id': None,
        'query_hash': b'\x01\x02\x03\x04',
        'query_plan_hash': b'\x05\x06\x07\x08',
        'plan_handle': b'\x09\x0a\x0b\x0c',
    }

    def _obfuscate_sql(sql_query, options=None):
        comments = [comment] if comment in sql_query else []
        return json.dumps({'query': sql_query, 'metadata': {'comments': comments}})

    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _obfuscate_sql
        result = check.statement_metrics._normalize_queries([row])

    assert result[0]['dd_comments'] == [comment]
    assert result[0]['text'] == statement_text
    assert not result[0]['is_proc']
    assert 'procedure_signature' not in result[0]
    assert 'procedure_text' not in result[0]
    assert mock_agent.call_count == 2


@pytest.mark.unit
def test_normalize_queries_recovers_agent_service_comment(instance_docker, datadog_agent):
    instance_docker['dbm'] = True
    instance_docker['query_metrics'] = {'enabled': True, 'run_sync': True}
    check = SQLServer(CHECK_NAME, {}, [instance_docker])

    comment = "/* service='datadog-agent' */"
    statement_text = "SELECT * FROM orders WHERE customer_id = @P1"
    row = {
        'statement_text': statement_text,
        'text': f"(@P1 int){comment} {statement_text}",
        'procedure_name': None,
        'schema_name': None,
        'sproc_object_id': None,
        'query_hash': b'\x01\x02\x03\x04',
        'query_plan_hash': b'\x05\x06\x07\x08',
        'plan_handle': b'\x09\x0a\x0b\x0c',
    }

    def _obfuscate_sql(sql_query, options=None):
        comments = [comment] if comment in sql_query else []
        return json.dumps({'query': sql_query, 'metadata': {'comments': comments}})

    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _obfuscate_sql
        result = check.statement_metrics._normalize_queries([row])

    assert result[0]['dd_comments'] == [comment]
    assert mock_agent.call_count == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    'text,statement_text,expected_comments',
    [
        pytest.param(
            '(@P1 int)SELECT * FROM orders WHERE customer_id = @P1',
            'SELECT * FROM orders WHERE customer_id = @P1',
            [],
            id='rpc_parameter_prefix',
        ),
        pytest.param(
            'SELECT ' + 'x' * 493,
            'SELECT ' + 'x' * 493 + ' FROM orders',
            [],
            id='full_text_truncated_at_500_characters',
        ),
        pytest.param(
            'SELECT 1; SELECT * FROM orders',
            'SELECT * FROM orders',
            [],
            id='multi_statement_batch',
        ),
        pytest.param(
            "/*dddbs='orders-service'*/ SELECT " + 'x' * 466,
            "/*dddbs='orders-service'*/ SELECT " + 'x' * 466 + ' FROM blocked_orders',
            ["/*dddbs='orders-service'*/"],
            id='idle_blocker_full_statement',
        ),
    ],
)
def test_normalize_queries_skips_unneeded_full_text_obfuscation(
    instance_docker, datadog_agent, text, statement_text, expected_comments
):
    instance_docker['dbm'] = True
    instance_docker['query_metrics'] = {'enabled': True, 'run_sync': True}
    check = SQLServer(CHECK_NAME, {}, [instance_docker])
    row = {
        'statement_text': statement_text,
        'text': text,
        'procedure_name': None,
        'schema_name': None,
        'sproc_object_id': None,
        'query_hash': b'\x01\x02\x03\x04',
        'query_plan_hash': b'\x05\x06\x07\x08',
        'plan_handle': b'\x09\x0a\x0b\x0c',
    }

    def _obfuscate_sql(sql_query, options=None):
        comment = "/*dddbs='orders-service'*/"
        comments = [comment] if comment in sql_query else []
        return json.dumps({'query': sql_query, 'metadata': {'comments': comments}})

    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = _obfuscate_sql
        result = check.statement_metrics._normalize_queries([row])

    assert result[0]['dd_comments'] == expected_comments
    assert mock_agent.call_count == 1


@pytest.mark.flaky
@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "configured_database,engine_edition,filter_to_configured_database",
    [
        pytest.param(None, None, False, id="no_database_configured_not_azure_sql"),  # should default to master
        pytest.param(
            "datadog_test-1", None, False, id="configured_database_datadog_test-1_not_azure_sql"
        ),  # should not filter to configured database datadog_test-1
        pytest.param(
            "master", None, False, id="configured_database_master_not_azure_sql"
        ),  # should use configured database master
        pytest.param(
            "datadog_test-1", ENGINE_EDITION_SQL_DATABASE, True, id="configured_database_datadog_test-1_azure_sql"
        ),  # should filter to configured database datadog_test-1
    ],
)
def test_statement_with_metrics_azure_sql_filtered_to_configured_database(
    aggregator,
    dd_run_check,
    dbm_instance,
    bob_conn,
    monkeypatch,
    configured_database,
    engine_edition,
    filter_to_configured_database,
):
    # Azure SQL Database stamps the DMVs in UTC, but the SQL Server under test uses its local time zone,
    # so filter the emulated Azure query on the server clock.
    monkeypatch.setattr(
        'datadog_checks.sqlserver.statements.STATEMENT_METRICS_QUERY_AZURE_SQL_DATABASE',
        STATEMENT_METRICS_QUERY_AZURE_SQL_DATABASE.replace("getutcdate()", "getdate()"),
    )
    if configured_database:
        dbm_instance['database'] = configured_database
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    if engine_edition:
        check.static_info_cache[STATIC_INFO_ENGINE_EDITION] = engine_edition

    def _execute_queries():
        bob_conn.execute_with_retries("SELECT * FROM ϑings", (), database="datadog_test-1")
        bob_conn.execute_with_retries("SELECT count(*) from sys.databases", (), database="master")

    dd_run_check(check)
    _execute_queries()
    dd_run_check(check)
    aggregator.reset()
    _execute_queries()
    dd_run_check(check)

    # dbm-metrics
    dbm_metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(dbm_metrics) == 1, "should have collected exactly one dbm-metrics payload"
    payload = dbm_metrics[0]
    # metrics rows
    sqlserver_rows = payload.get('sqlserver_rows', [])
    assert sqlserver_rows, "should have collected some sqlserver query metrics rows"
    if filter_to_configured_database:
        assert all(row['database_name'] == configured_database for row in sqlserver_rows), (
            "should have only collected metrics for configured database"
        )
    else:
        database_names = {row['database_name'] for row in sqlserver_rows}
        assert 'datadog_test-1' in database_names, "should have collected metrics for datadog_test-1 databases"
        assert 'master' in database_names, "should have collected metrics for master databases"


@pytest.mark.unit
@pytest.mark.parametrize(
    "collect_plans_value,expect_plans",
    [
        pytest.param(None, True, id="default_collects_plans"),
        pytest.param(True, True, id="explicitly_enabled"),
        pytest.param(False, False, id="disabled_skips_plans"),
    ],
)
def test_collect_execution_plans_toggle(instance_docker, collect_plans_value, expect_plans):
    """query_metrics.collect_plans=false skips plan loop while keeping metrics."""
    instance_docker['dbm'] = True
    query_metrics = {
        'enabled': True,
        'run_sync': True,
        'collection_interval': 0.1,
        'enforce_collection_interval_deadline': False,
    }
    if collect_plans_value is not None:
        query_metrics['collect_plans'] = collect_plans_value
    instance_docker['query_metrics'] = query_metrics

    check = SQLServer(CHECK_NAME, {}, [instance_docker])

    fake_row = _plan_row('abc123')

    fake_plan_event = {
        'dbm_type': 'plan',
        'db': {'query_signature': 'abc123', 'plan': {'definition': '<ShowPlanXML/>'}},
    }

    def _mock_collect_plans(*_args, **_kwargs):
        yield fake_plan_event

    with (
        mock.patch.object(
            check.statement_metrics,
            '_collect_metrics_rows',
            return_value=[fake_row],
        ),
        mock.patch.object(
            check.statement_metrics,
            '_collect_plans',
            side_effect=_mock_collect_plans,
        ) as mock_collect_plans,
        mock.patch.object(
            check.statement_metrics,
            '_rows_to_fqt_events',
            return_value=[],
        ),
        mock.patch.object(
            check.statement_metrics,
            '_to_metrics_payload',
            return_value={'sqlserver_rows': [fake_row]},
        ),
        mock.patch.object(check, 'database_monitoring_query_metrics'),
        mock.patch.object(check, 'database_monitoring_query_sample'),
        mock.patch.object(check.connection, 'open_managed_default_connection'),
        mock.patch.object(check.connection, 'get_managed_cursor'),
    ):
        check.statement_metrics.collect_statement_metrics_and_plans()

    if expect_plans:
        mock_collect_plans.assert_called_once()
    else:
        mock_collect_plans.assert_not_called()


@pytest.mark.unit
def test_plan_lookup_failure_allows_later_rows_and_retry(aggregator, dbm_instance):
    """A failed plan is tried once per pass without stopping later plans."""
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    failed_row = _plan_row('failed', plan_handle='failed-plan')
    duplicate_row = _plan_row('duplicate', plan_handle='failed-plan')
    later_row = _plan_row('later')
    plan = ('<ShowPlanXML/>', False)

    with mock.patch.object(
        check.statement_metrics,
        '_load_plan',
        side_effect=[RuntimeError('plan lookup timed out'), plan, plan],
    ) as load_plan:
        rows = [failed_row, duplicate_row, later_row]
        first_pass = list(check.statement_metrics._collect_plans(rows, mock.Mock(), float('inf')))
        assert failed_row['plan_handle'] not in check.statement_metrics._seen_plans_ratelimiter
        retry_pass = list(check.statement_metrics._collect_plans([failed_row], mock.Mock(), float('inf')))

    assert [event['db']['query_signature'] for event in first_pass] == [later_row['query_signature']]
    assert [call.args[0] for call in load_plan.call_args_list] == [
        failed_row['plan_handle'],
        later_row['plan_handle'],
        failed_row['plan_handle'],
    ]
    assert len(retry_pass) == 1
    aggregator.assert_metric(
        'dd.sqlserver.statements.error',
        value=1,
        tags=check.debug_tags() + ["error:load-plan-<class 'RuntimeError'>"],
    )


@pytest.mark.unit
def test_collect_plans_raw_signature_hashes_raw_plan(dbm_instance):
    """Plans of the same shape get distinct raw signatures, shared by each plan event and its raw copy."""
    dbm_instance['collect_raw_query_statement'] = {'enabled': True}
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    first_row = _plan_row('first')
    second_row = _plan_row('second')
    encrypted_row = _plan_row('encrypted')
    for row in (first_row, second_row, encrypted_row):
        row['query_plan_hash'] = 'shared-plan-hash'
    plans = [
        ('<ShowPlanXML><QueryPlan CompileTime="1"/></ShowPlanXML>', False),
        ('<ShowPlanXML><QueryPlan CompileTime="2"/></ShowPlanXML>', False),
        (None, True),
    ]

    with mock.patch.object(check.statement_metrics, '_load_plan', side_effect=plans):
        events = list(
            check.statement_metrics._collect_plans([first_row, second_row, encrypted_row], mock.Mock(), float('inf'))
        )

    raw_signatures = {
        (event['db']['query_signature'], event['dbm_type']): event['db']['plan'].get('raw_signature')
        for event in events
    }
    assert len(raw_signatures) == 6
    first_signature = raw_signatures[('first', 'plan')]
    second_signature = raw_signatures[('second', 'plan')]
    assert first_signature and second_signature
    assert raw_signatures[('first', 'rqp')] == first_signature
    assert raw_signatures[('second', 'rqp')] == second_signature
    assert first_signature != second_signature
    assert 'shared-plan-hash' not in (first_signature, second_signature)
    # no raw plan to look up, so no raw signature
    assert raw_signatures[('encrypted', 'plan')] is None
    assert raw_signatures[('encrypted', 'rqp')] is None


@pytest.mark.unit
def test_plan_lookup_failure_during_cancellation_propagates(dbm_instance):
    """Cancellation during a failing plan lookup still aborts plan collection."""
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    def cancel_during_lookup(*_args):
        check.statement_metrics._cancel_event.set()
        raise RuntimeError('connection closed')

    with (
        mock.patch.object(check.statement_metrics, '_load_plan', side_effect=cancel_during_lookup),
        pytest.raises(Exception, match='Job loop cancelled'),
    ):
        list(check.statement_metrics._collect_plans([_plan_row('cancelled')], mock.Mock(), float('inf')))


PLAN_EVENT_TIMESTAMP = 1_800_000_000.0
PAYLOAD_RAW_PLAN = '<ShowPlanXML><QueryPlan CompileTime="1"/></ShowPlanXML>'


def _expected_plan_event(check, row, definition, collection_errors, is_plan_encrypted) -> dict:
    """A plan event of `_collect_plans`, with its fields in the order they're serialized."""
    return {
        "host": check.reported_hostname,
        "database_instance": check.database_identifier,
        "ddagentversion": check.agent_version,
        "ddsource": "sqlserver",
        "ddtags": ",".join(check.tag_manager.get_tags() + ["db:master"]),
        "timestamp": PLAN_EVENT_TIMESTAMP * 1000,
        "dbm_type": "plan",
        "cloud_metadata": check.cloud_metadata,
        "sqlserver_version": check.static_info_cache.get(STATIC_INFO_VERSION, ""),
        "sqlserver_engine_edition": check.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, ""),
        "service": check._config.service,
        "db": {
            "instance": "master",
            "plan": {
                "definition": definition,
                "signature": row['query_plan_hash'],
                "collection_errors": collection_errors,
            },
            "query_signature": None if row['is_proc'] else row['query_signature'],
            "procedure_signature": row['procedure_signature'],
            "procedure_name": row['procedure_name'],
            "statement": row['procedure_text'] if row['is_proc'] else row['text'],
            "metadata": {"tables": row['dd_tables'], "commands": row['dd_commands'], "comments": row['dd_comments']},
        },
        "sqlserver": {
            "is_plan_encrypted": is_plan_encrypted,
            "is_statement_encrypted": row['is_encrypted'],
            "query_hash": row['query_hash'],
            "query_plan_hash": row['query_plan_hash'],
            "plan_handle": row['plan_handle'],
            "execution_count": row.get('execution_count'),
            "total_elapsed_time": row.get('total_elapsed_time'),
        },
    }


@pytest.mark.unit
@pytest.mark.parametrize('collect_raw_query_statement', [False, True], ids=['plan', 'raw_copy'])
@pytest.mark.parametrize('case', ['statement', 'procedure', 'obfuscation_error', 'encrypted'])
def test_collect_plans_payload(aggregator, dbm_instance, case, collect_raw_query_statement):
    """The serialized plan events, and their raw copies, have the fields and order the backend reads."""
    if collect_raw_query_statement:
        dbm_instance['collect_raw_query_statement'] = {'enabled': True}
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    check.static_info_cache[STATIC_INFO_VERSION] = 'Microsoft SQL Server 2022'
    check.static_info_cache[STATIC_INFO_ENGINE_EDITION] = ENGINE_EDITION_ENTERPRISE
    row = _plan_row('payload', plan_handle='proc-plan-handle' if case == 'procedure' else None)
    row.update(execution_count=3, total_elapsed_time=42)
    if case == 'procedure':
        row.update(procedure_text='CREATE PROCEDURE p AS SELECT 1', procedure_signature='proc-sig', procedure_name='p')
    if case == 'encrypted':
        row['is_encrypted'] = True
    raw_plan, is_plan_encrypted = (None, True) if case == 'encrypted' else (PAYLOAD_RAW_PLAN, False)
    definition = obfuscate_xml_plan(raw_plan, check._config.obfuscator_options) if raw_plan else None
    collection_errors = None
    obfuscate_patch = mock.patch('datadog_checks.sqlserver.statements.obfuscate_xml_plan', wraps=obfuscate_xml_plan)
    if case == 'obfuscation_error':
        definition = None
        collection_errors = [{'code': 'obfuscate_xml_plan_error', 'message': 'bad plan'}]
        obfuscate_patch = mock.patch(
            'datadog_checks.sqlserver.statements.obfuscate_xml_plan', side_effect=ValueError('bad plan')
        )
    if case == 'encrypted':
        collection_errors = [{'code': 'plan_encrypted', 'message': 'cannot collect encrypted plan'}]

    with (
        mock.patch.object(check.statement_metrics, '_load_plan', return_value=(raw_plan, is_plan_encrypted)),
        mock.patch('datadog_checks.sqlserver.statements.time.time', return_value=PLAN_EVENT_TIMESTAMP),
        obfuscate_patch,
    ):
        events = list(check.statement_metrics._collect_plans([row], mock.Mock(), float('inf')))

    plan_event = _expected_plan_event(check, row, definition, collection_errors, is_plan_encrypted)
    expected = [plan_event]
    if collect_raw_query_statement:
        raw_plan_event = deepcopy(plan_event)
        raw_plan_event['dbm_type'] = 'rqp'
        raw_plan_event['db']['plan']['definition'] = raw_plan
        if raw_plan:
            plan_event['db']['plan']['raw_signature'] = compute_sql_signature(raw_plan)
            raw_plan_event['db']['plan']['raw_signature'] = compute_sql_signature(raw_plan)
        expected = [raw_plan_event, plan_event]
    assert [json.dumps(event, default=default_json_event_encoding) for event in events] == [
        json.dumps(event, default=default_json_event_encoding) for event in expected
    ]
    if case == 'obfuscation_error':
        aggregator.assert_metric(
            'dd.sqlserver.statements.error',
            value=1,
            tags=check.debug_tags() + ["error:obfuscate-xml-plan-<class 'ValueError'>"],
        )


def _query_stats_row(
    query_plan_hash: str, procedure_name: str | None, execution_count: int, total_physical_reads: int
) -> dict[str, object]:
    return {
        'database_name': 'master',
        'query_signature': 'sig',
        'query_hash': 'query-hash',
        'query_plan_hash': query_plan_hash,
        'procedure_name': procedure_name,
        'execution_count': execution_count,
        'total_physical_reads': total_physical_reads,
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    'a, b, expected_both_ran',
    [
        pytest.param(('A', None), ('B', None), [(None, 13, 130)], id='two-plans'),
        pytest.param(('P', 'dbo.p1'), ('P', 'dbo.p2'), [('dbo.p1', 10, 100), ('dbo.p2', 3, 30)], id='two-procedures'),
    ],
)
def test_query_metrics_do_not_report_lifetime_counters_of_returning_row(instance_docker, a, b, expected_both_ran):
    """Two query stats groups of one statement, where idle B leaves the collection and then comes back.

    Regression test for SDBM-3132 and SDBM-1143: B's whole lifetime counter was reported as one interval.
    """
    instance_docker['dbm'] = True
    check = SQLServer(CHECK_NAME, {}, [instance_docker])
    collections = [
        [_query_stats_row(*a, 100, 1_000), _query_stats_row(*b, 50_000, 700_000)],
        [_query_stats_row(*a, 110, 1_100), _query_stats_row(*b, 50_003, 700_030)],
        [_query_stats_row(*a, 120, 1_200)],
        [_query_stats_row(*a, 130, 1_300), _query_stats_row(*b, 50_008, 700_080)],
    ]
    reported = []
    for rows in collections:
        with (
            mock.patch.object(check.statement_metrics, '_load_raw_query_metrics_rows', return_value=rows),
            mock.patch.object(check.statement_metrics, '_normalize_queries', side_effect=lambda r: r),
        ):
            result = check.statement_metrics._collect_metrics_rows(mock.Mock())
        reported.append(sorted((r['procedure_name'], r['execution_count'], r['total_physical_reads']) for r in result))

    assert reported == [
        [],
        expected_both_ran,
        [(a[1], 10, 100)],
        [(a[1], 10, 100)],
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    'is_proc, is_encrypted, start_offset, end_offset, expected_offsets',
    [
        pytest.param(False, False, 40, 136, (40, 136), id='statement'),
        pytest.param(False, False, None, None, (0, -1), id='statement-missing-offsets'),
        pytest.param(True, False, 40, 136, (0, -1), id='procedure'),
        pytest.param(False, True, 40, 136, (0, -1), id='encrypted'),
    ],
)
def test_collect_plans_uses_text_query_plan_offsets(
    dbm_instance, is_proc, is_encrypted, start_offset, end_offset, expected_offsets
):
    """Cached plan lookups use sys.dm_exec_text_query_plan with statement offsets for non-procedures and (0, -1) for
    procedures and encrypted statements so deeply nested plans (>128 XML levels) are not dropped as NULL.
    """
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])
    row = _plan_row('offsets', plan_handle='proc-handle' if is_proc else None)
    row['is_encrypted'] = is_encrypted
    if start_offset is not None:
        row['statement_start_offset'] = start_offset
    if end_offset is not None:
        row['statement_end_offset'] = end_offset
    if is_proc:
        row.update(
            procedure_text='CREATE PROCEDURE dbo.p AS SELECT 1', procedure_signature='psig', procedure_name='dbo.p'
        )

    cursor = mock.Mock()
    cursor.fetchone.return_value = (None, True) if is_encrypted else (PAYLOAD_RAW_PLAN, False)

    events = list(check.statement_metrics._collect_plans([row], cursor, float('inf')))

    cursor.execute.assert_called_once_with(PLAN_LOOKUP_QUERY, ('0x' + row['plan_handle'], *expected_offsets))
    assert len(events) == 1
    if is_encrypted:
        assert events[0]['db']['plan']['definition'] is None
        assert events[0]['sqlserver']['is_plan_encrypted'] is True
    else:
        assert events[0]['db']['plan']['definition'] is not None


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_deeply_nested_procedure_plan_collected(aggregator, dd_run_check, dbm_instance, bob_conn, sa_conn):
    """A stored procedure whose compiled XML plan exceeds 128 nested levels returns NULL from sys.dm_exec_query_plan,
    so plan collection must still capture its whole-procedure plan via sys.dm_exec_text_query_plan.
    """
    proc_name = 'deeplyNestedPlanProc'
    branches = [
        f"{'IF' if i == 0 else 'ELSE IF'} @p = {i} SELECT v FROM (VALUES (1), (2)) AS t(v) WHERE v = @p"
        for i in range(45)
    ]
    branches.append('ELSE SELECT 0')
    create_sql = (
        f'CREATE OR ALTER PROCEDURE dbo.{proc_name} @p INT AS BEGIN SET NOCOUNT ON;\n' + '\n'.join(branches) + '\nEND'
    )

    with sa_conn.cursor() as cursor:
        cursor.execute('USE master')
        cursor.execute(create_sql)
        cursor.execute(f'GRANT EXECUTE ON dbo.{proc_name} TO bob')

    try:
        dbm_instance['query_metrics']['lookback_window'] = 60
        check = SQLServer(CHECK_NAME, {}, [dbm_instance])

        dd_run_check(check)
        bob_conn.execute_with_retries(f'EXEC dbo.{proc_name} @p = 1', (), database='master')
        dd_run_check(check)
        aggregator.reset()
        bob_conn.execute_with_retries(f'EXEC dbo.{proc_name} @p = 1', (), database='master')
        dd_run_check(check)

        # Verify the fixture actually exceeds SQL Server's 128-level XML limit on sys.dm_exec_query_plan.
        with sa_conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT TOP 1 CAST(qp.query_plan AS NVARCHAR(MAX))
                FROM sys.dm_exec_procedure_stats eps
                CROSS APPLY sys.dm_exec_query_plan(eps.plan_handle) qp
                WHERE OBJECT_NAME(eps.object_id, eps.database_id) = ?
                """,
                (proc_name,),
            )
            row = cursor.fetchone()
            assert row is not None and row[0] is None, 'expected sys.dm_exec_query_plan to return NULL for >128 levels'

        dbm_samples = aggregator.get_event_platform_events('dbm-samples')
        plan_events = [
            e
            for e in dbm_samples
            if e.get('dbm_type') == 'plan' and e['db'].get('procedure_name') == f'dbo.{proc_name.lower()}'
        ]
        assert len(plan_events) == 1
        definition = plan_events[0]['db']['plan']['definition']
        assert definition, 'expected whole-procedure plan definition to be collected'
        parsed_plan = ET.fromstring(definition.encode('utf-8'))
        assert parsed_plan.tag.endswith('ShowPlanXML')
        assert plan_events[0]['db']['query_signature'] is None
        assert plan_events[0]['db']['procedure_signature']
    finally:
        with sa_conn.cursor() as cursor:
            cursor.execute('USE master')
            cursor.execute(f'DROP PROCEDURE IF EXISTS dbo.{proc_name}')


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_multi_statement_batch_collects_statement_level_plans(aggregator, dd_run_check, dbm_instance, sa_conn):
    """Each statement in a multi-statement ad-hoc batch receives only its own ShowPlanXML via statement offsets
    rather than the whole batch plan.
    """
    batch = (
        'DECLARE @x INT = 1;\n'
        'SELECT name AS batch_stmt_one FROM sys.databases WHERE database_id = @x;\n'
        'SELECT state_desc AS batch_stmt_two FROM sys.databases WHERE database_id = @x + 1;'
    )

    def _run_batch():
        with sa_conn.cursor() as cursor:
            cursor.execute('USE master')
            cursor.execute(batch)
            while cursor.nextset():
                pass

    dbm_instance['query_metrics']['lookback_window'] = 60
    check = SQLServer(CHECK_NAME, {}, [dbm_instance])

    dd_run_check(check)
    _run_batch()
    dd_run_check(check)
    _run_batch()
    dd_run_check(check)

    dbm_samples = aggregator.get_event_platform_events('dbm-samples')
    plan_events = [
        e
        for e in dbm_samples
        if e.get('dbm_type') == 'plan'
        and not e['db'].get('procedure_name')
        and (
            'batch_stmt_one' in (e['db'].get('statement') or '') or 'batch_stmt_two' in (e['db'].get('statement') or '')
        )
    ]
    assert len(plan_events) == 2
    assert plan_events[0]['sqlserver']['plan_handle'] == plan_events[1]['sqlserver']['plan_handle']
    for event in plan_events:
        assert event['db']['query_signature']
        definition = event['db']['plan']['definition']
        assert definition
        parsed_plan = ET.fromstring(definition.encode('utf-8'))
        stmts = parsed_plan.findall('.//{*}StmtSimple')
        assert len(stmts) == 1
        marker = 'batch_stmt_one' if 'batch_stmt_one' in event['db']['statement'] else 'batch_stmt_two'
        other = 'batch_stmt_two' if marker == 'batch_stmt_one' else 'batch_stmt_one'
        assert marker in stmts[0].attrib.get('StatementText', '')
        assert other not in definition
