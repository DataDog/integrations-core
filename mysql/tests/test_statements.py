# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import logging
import re
import time
from collections import Counter
from concurrent.futures.thread import ThreadPoolExecutor
from contextlib import closing
from os import environ

import mock
import pymysql
import pytest
from packaging.version import parse as parse_version

from datadog_checks.base.utils.db.sql import compute_sql_signature
from datadog_checks.base.utils.db.utils import DBMAsyncJob, RateLimitingTTLCache
from datadog_checks.base.utils.serialization import json, to_json
from datadog_checks.mysql import MySql, statements
from datadog_checks.mysql.config import MySQLConfig
from datadog_checks.mysql.statement_samples import MySQLStatementSamples, StatementTruncationState

from . import common
from .common import MYSQL_FLAVOR, MYSQL_REPLICATION, MYSQL_VERSION_PARSED
from .utils import obfuscate_exec_plan_literals, obfuscate_sql_literals

logger = logging.getLogger(__name__)

statement_samples_keys = ["query_samples", "statement_samples"]

# default test query to use that is guaranteed to succeed as it's using a fully qualified table name so it doesn't
# depend on a default schema being set on the connection
DEFAULT_FQ_SUCCESS_QUERY = "SELECT * FROM information_schema.TABLES"

CLOSE_TO_ZERO_INTERVAL = 0.0000001


@pytest.fixture
def dbm_instance(instance_complex):
    instance_complex['dbm'] = True
    instance_complex['disable_generic_tags'] = False
    # set the default for tests to run sychronously to ensure we don't have orphaned threads running around
    instance_complex['query_samples'] = {'enabled': True, 'run_sync': True, 'collection_interval': 1}
    # Set collection_interval close to 0. This is needed if the test runs the check multiple times.
    # This prevents DBMAsync from skipping job executions, as it is designed
    # to not execute jobs more frequently than their collection period.
    instance_complex['query_metrics'] = {
        'enabled': True,
        'run_sync': True,
        'collection_interval': CLOSE_TO_ZERO_INTERVAL,
    }
    # don't need query activity for these tests
    instance_complex['query_activity'] = {'enabled': False}
    instance_complex['collect_settings'] = {'enabled': False}
    return instance_complex


dbm_enabled_keys = ["dbm", "deep_database_monitoring"]


@pytest.mark.parametrize("dbm_enabled_key", dbm_enabled_keys)
@pytest.mark.parametrize("dbm_enabled", [True, False])
def test_dbm_enabled_config(dbm_instance, dbm_enabled_key, dbm_enabled):
    # test to make sure we continue to support the old key
    for k in dbm_enabled_keys:
        dbm_instance.pop(k, None)
    dbm_instance[dbm_enabled_key] = dbm_enabled
    mysql_check = MySql(common.CHECK_NAME, {}, instances=[dbm_instance])
    assert mysql_check._config.dbm_enabled == dbm_enabled


@pytest.fixture(autouse=True)
def stop_orphaned_threads():
    # make sure we shut down any orphaned threads and create a new Executor for each test
    DBMAsyncJob.executor.shutdown(wait=True)
    DBMAsyncJob.executor = ThreadPoolExecutor()


@pytest.mark.unit
@pytest.mark.parametrize("statement_samples_key", statement_samples_keys)
@pytest.mark.parametrize("statement_samples_enabled", [True, False])
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_samples_enabled_config(dbm_instance, statement_samples_key, statement_samples_enabled):
    # test to make sure we continue to support the old key
    for k in statement_samples_keys:
        dbm_instance.pop(k, None)
    dbm_instance[statement_samples_key] = {'enabled': statement_samples_enabled}
    mysql_check = MySql(common.CHECK_NAME, {}, instances=[dbm_instance])
    assert mysql_check.statement_samples._enabled == statement_samples_enabled


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
# these queries are formatted the same way they appear in events_statements_summary_by_digest to make the test simpler
@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM `testdb` . `users`",
        # include one long query that exceeds truncation limit so we can confirm the truncation is happening
        "SELECT `hello_how_is_it_going_this_is_a_very_long_table_alias_name` . `name` , "
        "`hello_how_is_it_going_this_is_a_very_long_table_alias_name` . `age` FROM `testdb` . `users` "
        "`hello_how_is_it_going_this_is_a_very_long_table_alias_name` JOIN `testdb` . `users` `B` ON "
        "`hello_how_is_it_going_this_is_a_very_long_table_alias_name` . `name` = `B` . `name`",
    ],
)
@pytest.mark.parametrize("default_schema", [None, "testdb"])
@pytest.mark.parametrize("aurora_replication_role", [None, "writer", "reader"])
@pytest.mark.parametrize("only_query_recent_statements", [False, True])
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_metrics(
    aggregator,
    dd_run_check,
    dbm_instance,
    query,
    default_schema,
    datadog_agent,
    aurora_replication_role,
    only_query_recent_statements,
):
    dbm_instance['query_metrics']['only_query_recent_statements'] = only_query_recent_statements
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    def run_query(q):
        with mysql_check._connect() as db:
            with closing(db.cursor()) as cursor:
                if default_schema:
                    cursor.execute("USE " + default_schema)
                cursor.execute(q)

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as m_obfuscate_sql,
        mock.patch.object(
            mysql_check, '_get_aurora_replication_role', passthrough=True
        ) as m_get_aurora_replication_role,
        mock.patch(
            'datadog_checks.mysql.global_variables.GlobalVariables.is_aurora', new_callable=mock.PropertyMock
        ) as m_is_aurora,
    ):
        m_obfuscate_sql.side_effect = _obfuscate_sql
        m_get_aurora_replication_role.return_value = None
        m_is_aurora.return_value = False
        if aurora_replication_role:
            m_is_aurora.return_value = True
            m_get_aurora_replication_role.return_value = aurora_replication_role

        # Run a query
        run_query(query)
        dd_run_check(mysql_check)

        # Run the query and check a second time so statement metrics are computed from the previous run
        run_query(query)
        dd_run_check(mysql_check)

    events = aggregator.get_event_platform_events("dbm-metrics")
    assert len(events) == 1
    event = events[0]

    assert event['host'] == 'stubbed.hostname'
    assert event['ddagentversion'] == datadog_agent.get_version()
    assert event['mysql_version'] == mysql_check.version.version + '+' + mysql_check.version.build
    assert event['mysql_flavor'] == mysql_check.version.flavor
    assert event['timestamp'] > 0
    assert event['min_collection_interval'] == dbm_instance['query_metrics']['collection_interval']
    expected_tags = set(_expected_dbm_instance_tags(dbm_instance, mysql_check))
    if aurora_replication_role:
        expected_tags.add("replication_role:" + aurora_replication_role)
    elif MYSQL_FLAVOR.lower() in ('mysql', 'percona') and MYSQL_REPLICATION == 'classic':
        expected_tags.add("replication_role:primary")
    assert set(event['tags']) == expected_tags
    query_signature = compute_sql_signature(query)
    matching_rows = [r for r in event['mysql_rows'] if r['query_signature'] == query_signature]
    assert len(matching_rows) == 1
    row = matching_rows[0]

    assert row['digest']
    assert row['schema_name'] == default_schema
    assert row['digest_text'].strip() == query.strip()

    for col in statements.METRICS_COLUMNS:
        assert type(row[col]) in (float, int)

    events = aggregator.get_event_platform_events("dbm-samples")
    assert len(events) > 0
    fqt_events = [e for e in events if e.get('dbm_type') == 'fqt']
    assert len(fqt_events) > 0
    matching = [e for e in fqt_events if e['db']['query_signature'] == query_signature]
    assert len(matching) == 1
    event = matching[0]
    assert event['db']['query_signature'] == query_signature
    assert event['db']['statement'] == query
    assert event['mysql']['schema'] == default_schema
    assert event['timestamp'] > 0
    assert event['host'] == 'stubbed.hostname'
    assert event['ddagentversion'] == datadog_agent.get_version()


def _obfuscate_sql(query, options=None):
    return re.sub(r'\s+', ' ', query or '').strip()


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize("collect_prepared_statements", [True, False])
def test_statement_metrics_prepared_statements(
    aggregator, dd_run_check, dbm_instance, bob_conn, collect_prepared_statements
):
    if MYSQL_FLAVOR == 'mariadb' and MYSQL_VERSION_PARSED < parse_version('10.5.0'):
        pytest.skip("prepared_statements_instances is unavailable on MariaDB < 10.5")

    dbm_instance['query_metrics']['only_query_recent_statements'] = False
    dbm_instance['query_metrics']['collect_prepared_statements'] = collect_prepared_statements
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    prepared_sql = DEFAULT_FQ_SUCCESS_QUERY

    # Keep the session open so the prepared statement remains present while the check runs
    with closing(bob_conn.cursor()) as cursor:
        cursor.execute("PREPARE ps1 FROM '{}'".format(prepared_sql))
        cursor.execute("EXECUTE ps1")
        dd_run_check(mysql_check)
        cursor.execute("EXECUTE ps1")
        dd_run_check(mysql_check)
        cursor.execute("DEALLOCATE PREPARE ps1")

    events = aggregator.get_event_platform_events("dbm-metrics")
    assert len(events) == 1
    event = events[0]

    query_sig = compute_sql_signature(prepared_sql)
    matching_rows = [r for r in event['mysql_rows'] if r['query_signature'] == query_sig]
    if collect_prepared_statements:
        assert len(matching_rows) == 1, "expected one row for prepared statement"
    else:
        assert len(matching_rows) == 0, "no rows for prepared statement"


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_metrics_with_duplicates(aggregator, dd_run_check, dbm_instance, datadog_agent):
    query_one = 'select * from information_schema.processlist where state in (\'starting\')'
    query_two = 'select * from information_schema.processlist where state in (\'starting\', \'Waiting on empty queue\')'
    normalized_query = 'SELECT * FROM `information_schema` . `processlist` where state in ( ? )'
    # The query signature should match the query and consistency of this tag has product impact. Do not change
    # the query signature for this test unless you know what you're doing. The query digest is determined by
    # mysql and varies across versions.
    query_signature = '94caeb4c54f97849'

    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    def obfuscate_sql(query, options=None):
        if 'WHERE `state`' in query:
            return normalized_query
        return query

    def run_query(q):
        with mysql_check._connect() as db:
            with closing(db.cursor()) as cursor:
                cursor.execute(q)

    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = obfuscate_sql
        # Run two queries that map to the same normalized one
        run_query(query_one)
        run_query(query_two)
        dd_run_check(mysql_check)

        # Run the queries again and check a second time so statement metrics are computed from the previous run using
        # the merged stats of the two queries
        run_query(query_one)
        run_query(query_two)
        dd_run_check(mysql_check)

    events = aggregator.get_event_platform_events("dbm-metrics")
    assert len(events) == 1
    event = events[0]

    matching_rows = [r for r in event['mysql_rows'] if r['query_signature'] == query_signature]
    assert len(matching_rows) == 1
    row = matching_rows[0]

    assert row['query_signature'] == query_signature
    assert row['count_star'] == 2


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_statement_metrics_new_prepared_statement_instance_does_not_inflate(
    aggregator, dd_run_check, dbm_instance, bob_conn, datadog_agent
):
    if MYSQL_FLAVOR == 'mariadb' and MYSQL_VERSION_PARSED < parse_version('10.5.0'):
        pytest.skip("prepared_statements_instances is unavailable on MariaDB < 10.5")

    dbm_instance['query_metrics']['only_query_recent_statements'] = False
    dbm_instance['query_metrics']['collect_prepared_statements'] = True
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    prepared_sql = DEFAULT_FQ_SUCCESS_QUERY
    query_signature = compute_sql_signature(prepared_sql)

    # one session so both instances stay live across the checks
    with closing(bob_conn.cursor()) as cursor:
        cursor.execute("PREPARE ps1 FROM '{}'".format(prepared_sql))
        cursor.execute("EXECUTE ps1")
        dd_run_check(mysql_check)  # baseline the signature with ps1
        cursor.execute("EXECUTE ps1")  # +1 real delta
        # ps2: second instance, same sql_text, distinct object_instance_begin
        cursor.execute("PREPARE ps2 FROM '{}'".format(prepared_sql))
        for _ in range(5):
            cursor.execute("EXECUTE ps2")
        dd_run_check(mysql_check)
        cursor.execute("DEALLOCATE PREPARE ps1")
        cursor.execute("DEALLOCATE PREPARE ps2")

    events = aggregator.get_event_platform_events("dbm-metrics")
    matching_rows = [r for e in events for r in e['mysql_rows'] if r['query_signature'] == query_signature]
    assert len(matching_rows) == 1
    # only ps1's +1 is counted; ps2 is baselined, not dumped
    assert matching_rows[0]['count_star'] == 1


@pytest.mark.unit
def test_statement_metrics_baselines_new_digest_before_merging_query_signature(dbm_instance, datadog_agent):
    normalized_query = 'SELECT * FROM `employees` WHERE `id` = ?'
    query_signature = compute_sql_signature(normalized_query)
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    def row(digest, digest_text, count_star):
        return {
            '_dd_statement_id': None,
            'schema_name': 'personio',
            'digest': digest,
            'digest_text': digest_text,
            'count_star': count_star,
            'last_seen': time.time(),
        }

    rows_by_run = iter(
        [
            [row('digest-a', 'SELECT * FROM employees WHERE id = ?', 100)],
            [
                row('digest-a', 'SELECT * FROM employees WHERE id = ?', 110),
                row('digest-b', 'SELECT * FROM employees WHERE id IN (?)', 5000),
            ],
        ]
    )

    def obfuscate_sql(query, options=None):
        return json.dumps({'query': normalized_query, 'metadata': {}})

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent,
        mock.patch.object(mysql_check.statement_metrics, '_get_statement_count'),
        mock.patch.object(mysql_check.statement_metrics, '_query_summary_per_statement', side_effect=rows_by_run),
    ):
        mock_agent.side_effect = obfuscate_sql

        assert mysql_check.statement_metrics._collect_per_statement_metrics([]) == []
        rows = mysql_check.statement_metrics._collect_per_statement_metrics([])

    assert len(rows) == 1
    assert rows[0]['query_signature'] == query_signature
    assert rows[0]['count_star'] == 10
    assert '_dd_statement_id' not in rows[0]


@pytest.mark.unit
def test_statement_metrics_baselines_new_prepared_statement_instance_before_merging_query_signature(
    dbm_instance, datadog_agent
):
    # Two instances (distinct object_instance_begin), same sql_text => same signature. Prepared rows have a NULL
    # digest, so they must be diffed per instance; a newly-seen instance is baselined, not dumped.
    normalized_query = 'SELECT `id` FROM `dbm_order` WHERE `id` = ?'
    query_signature = compute_sql_signature(normalized_query)
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    def row(object_instance_begin, count_star):
        return {
            '_dd_statement_id': object_instance_begin,
            'schema_name': 'personio',
            'digest': None,
            'digest_text': 'SELECT id FROM dbm_order WHERE id = ?',
            'count_star': count_star,
            'last_seen': time.time(),
        }

    rows_by_run = iter(
        [
            [row(1001, 100)],
            [
                row(1001, 110),
                row(2002, 5000),  # a newly-prepared instance of the same statement
            ],
        ]
    )

    def obfuscate_sql(query, options=None):
        return json.dumps({'query': normalized_query, 'metadata': {}})

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent,
        mock.patch.object(mysql_check.statement_metrics, '_get_statement_count'),
        mock.patch.object(mysql_check.statement_metrics, '_query_summary_per_statement', side_effect=rows_by_run),
    ):
        mock_agent.side_effect = obfuscate_sql

        assert mysql_check.statement_metrics._collect_per_statement_metrics([]) == []
        rows = mysql_check.statement_metrics._collect_per_statement_metrics([])

    assert len(rows) == 1
    assert rows[0]['query_signature'] == query_signature
    # only 1001's delta (10) is counted; new instance 2002 is baselined, not dumped
    assert rows[0]['count_star'] == 10
    assert '_dd_statement_id' not in rows[0]


@pytest.mark.unit
def test_statement_metrics_reused_prepared_statement_instance_id_is_not_merged(dbm_instance, datadog_agent):
    # object_instance_begin is a reusable memory address: after a statement is deallocated its id can be handed to
    # a different one. A recycled id (different sql_text/signature) must not merge with the stale cached row.
    normalized_a = 'SELECT `id` FROM `dbm_order` WHERE `id` = ?'
    normalized_b = 'SELECT `name` FROM `dbm_user` WHERE `id` = ?'
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    def row(object_instance_begin, digest_text, count_star):
        return {
            '_dd_statement_id': object_instance_begin,
            'schema_name': 'personio',
            'digest': None,
            'digest_text': digest_text,
            'count_star': count_star,
            'last_seen': time.time(),
        }

    rows_by_run = iter(
        [
            [row(1001, 'SELECT id FROM dbm_order WHERE id = ?', 100)],
            # 1001 deallocated, then reused by a different statement
            [row(1001, 'SELECT name FROM dbm_user WHERE id = ?', 5000)],
        ]
    )

    def obfuscate_sql(query, options=None):
        normalized = normalized_a if 'dbm_order' in query else normalized_b
        return json.dumps({'query': normalized, 'metadata': {}})

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent,
        mock.patch.object(mysql_check.statement_metrics, '_get_statement_count'),
        mock.patch.object(mysql_check.statement_metrics, '_query_summary_per_statement', side_effect=rows_by_run),
    ):
        mock_agent.side_effect = obfuscate_sql

        assert mysql_check.statement_metrics._collect_per_statement_metrics([]) == []
        rows = mysql_check.statement_metrics._collect_per_statement_metrics([])

    # the reused id is a different statement => baselined, not merged with the stale row
    assert rows == []


@pytest.mark.unit
def test_statement_metrics_deallocated_prepared_statement_instances_are_not_retained(dbm_instance, datadog_agent):
    # Clients that re-prepare a statement for every execution produce a new object_instance_begin per run. Once an
    # instance is gone from prepared_statements_instances its cached row must be dropped, or the cache grows forever
    # for any signature that stays active.
    normalized_query = 'SELECT `id` FROM `dbm_order` WHERE `id` = ?'
    query_signature = compute_sql_signature(normalized_query)
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    statement_metrics = mysql_check.statement_metrics
    runs = 50

    def prepared_row(object_instance_begin, count_star):
        return {
            '_dd_statement_id': object_instance_begin,
            'schema_name': 'personio',
            'digest': None,
            'digest_text': 'SELECT id FROM dbm_order WHERE id = ?',
            'count_star': count_star,
            'last_seen': time.time(),
        }

    def obfuscate_sql(query, options=None):
        return json.dumps({'query': normalized_query, 'metadata': {}})

    rows_by_run = iter([[prepared_row(1000 + run, 1)] for run in range(runs)])

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent,
        mock.patch.object(statement_metrics, '_get_statement_count'),
        mock.patch.object(statement_metrics, '_query_summary_per_statement', side_effect=rows_by_run),
    ):
        mock_agent.side_effect = obfuscate_sql

        for _ in range(runs):
            statement_metrics._collect_per_statement_metrics([])

    assert len(statement_metrics._statement_rows[('personio', query_signature)]) == 1
    assert len(statement_metrics._state._previous_statements) == 1


@pytest.mark.unit
def test_statement_metrics_live_prepared_statement_instance_keeps_its_baseline(dbm_instance, datadog_agent):
    # Dropping deallocated instances must not touch instances that are still allocated, or digests that are absent
    # from a run: those rows are kept so a statement that returns later is diffed rather than dumped.
    normalized_query = 'SELECT `id` FROM `dbm_order` WHERE `id` = ?'
    query_signature = compute_sql_signature(normalized_query)
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    statement_metrics = mysql_check.statement_metrics

    def prepared_row(object_instance_begin, count_star):
        return {
            '_dd_statement_id': object_instance_begin,
            'schema_name': 'personio',
            'digest': None,
            'digest_text': 'SELECT id FROM dbm_order WHERE id = ?',
            'count_star': count_star,
            'last_seen': time.time(),
        }

    def digest_row(count_star):
        return {
            '_dd_statement_id': None,
            'schema_name': 'personio',
            'digest': 'digest-a',
            'digest_text': 'SELECT id FROM dbm_order WHERE id = ?',
            'count_star': count_star,
            'last_seen': time.time(),
        }

    rows_by_run = iter(
        [
            [digest_row(100), prepared_row(1001, 10), prepared_row(2002, 20)],
            # the digest row is absent and 2002 was deallocated; 1001 is still allocated
            [prepared_row(1001, 15)],
            [digest_row(107), prepared_row(1001, 18)],
        ]
    )

    def obfuscate_sql(query, options=None):
        return json.dumps({'query': normalized_query, 'metadata': {}})

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent,
        mock.patch.object(statement_metrics, '_get_statement_count'),
        mock.patch.object(statement_metrics, '_query_summary_per_statement', side_effect=rows_by_run),
    ):
        mock_agent.side_effect = obfuscate_sql

        assert statement_metrics._collect_per_statement_metrics([]) == []
        second = statement_metrics._collect_per_statement_metrics([])
        third = statement_metrics._collect_per_statement_metrics([])

    assert [row['count_star'] for row in second] == [5]
    # digest-a contributes its delta (7) and 1001 contributes 3
    assert [row['count_star'] for row in third] == [10]
    assert len(statement_metrics._statement_rows[('personio', query_signature)]) == 2


@pytest.mark.unit
def test_statement_metrics_drops_torn_null_digest_rows(dbm_instance, datadog_agent):
    # Regression test for #26288: during a concurrent TRUNCATE of events_statements_summary_by_digest,
    # MySQL can emit torn rows with digest=None and non-null digest_text. Those rows must be dropped
    # while keeping normal digest rows, the legitimate table-full overflow row (digest=None, digest_text=None),
    # and prepared statement rows (_dd_statement_id!=None, digest=None).
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    statement_metrics = mysql_check.statement_metrics

    def make_row(digest, digest_text, count_star, timer_wait, statement_id=None, schema_name=None):
        return {
            '_dd_statement_id': statement_id,
            'schema_name': schema_name,
            'digest': digest,
            'digest_text': digest_text,
            'count_star': count_star,
            'sum_timer_wait': timer_wait,
            'last_seen': time.time(),
        }

    def obfuscate_sql(query, options=None):
        return json.dumps({'query': query, 'metadata': {}})

    rows_by_run = iter(
        [
            [
                make_row('aaa', 'SELECT 1', 1, 10**9),
                make_row(None, 'SELECT 1', 2, 2 * 10**9),  # torn digest row
                make_row(None, None, 10, 10**9),  # table-full overflow row
                make_row(None, 'SELECT 2', 5, 10**9, statement_id=1001),  # prepared statement
            ],
            [
                make_row('bbb', 'TRUNCATE', 1, 10**9),
                make_row(None, 'TRUNCATE', 1, 10**9),  # torn digest row
                make_row(None, None, 12, 3 * 10**9),
                make_row(None, 'SELECT 2', 7, 2 * 10**9, statement_id=1001),
            ],
            # Alternate updates across buckets (which flips TTLCache order); a second torn row for SELECT 1
            # with higher counters would double-count if torn rows were not filtered out.
            [
                make_row('aaa', 'SELECT 1', 2, 2 * 10**9),
                make_row(None, 'SELECT 1', 5, 5 * 10**9),  # second torn digest row
                make_row(None, 'SELECT 2', 7, 2 * 10**9, statement_id=1001),
            ],
            [make_row('bbb', 'TRUNCATE', 2, 2 * 10**9), make_row(None, 'SELECT 2', 7, 2 * 10**9, statement_id=1001)],
        ]
    )

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent,
        mock.patch.object(statement_metrics, '_get_statement_count'),
        mock.patch.object(statement_metrics, '_query_summary_per_statement', side_effect=rows_by_run),
    ):
        mock_agent.side_effect = obfuscate_sql

        assert statement_metrics._collect_per_statement_metrics([]) == []
        run2 = statement_metrics._collect_per_statement_metrics([])
        run3 = statement_metrics._collect_per_statement_metrics([])
        run4 = statement_metrics._collect_per_statement_metrics([])

    # Run 2 emits only the overflow row (+2) and prepared statement (+2), never the torn rows
    run2_by_text = {r['digest_text']: r for r in run2}
    assert set(run2_by_text) == {None, 'SELECT 2'}
    assert run2_by_text[None]['count_star'] == 2
    assert run2_by_text[None]['sum_timer_wait'] == 2 * 10**9
    assert run2_by_text['SELECT 2']['count_star'] == 2
    assert run2_by_text['SELECT 2']['sum_timer_wait'] == 10**9

    # Runs 3 and 4 emit only the real query deltas with their real digests, no compounding
    assert [(r['digest'], r['count_star'], r['sum_timer_wait']) for r in run3] == [('aaa', 1, 10**9)]
    assert [(r['digest'], r['count_star'], r['sum_timer_wait']) for r in run4] == [('bbb', 1, 10**9)]
    assert json.dumps(run4)


@pytest.mark.unit
def test_statement_metrics_same_digest_different_signature_does_not_collide(dbm_instance, datadog_agent):
    # Regression test for #26288: if two digest rows share (schema_name, digest) but normalize to
    # different query_signatures (e.g., a torn row with non-null digest and null digest_text), they sit in
    # separate _statement_rows buckets and must have distinct state keys so they never collide or compound.
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    statement_metrics = mysql_check.statement_metrics

    def make_row(digest, digest_text, count_star, timer_wait):
        return {
            '_dd_statement_id': None,
            'schema_name': None,
            'digest': digest,
            'digest_text': digest_text,
            'count_star': count_star,
            'sum_timer_wait': timer_wait,
            'last_seen': time.time(),
        }

    def obfuscate_sql(query, options=None):
        return json.dumps({'query': query, 'metadata': {}})

    rows_by_run = iter(
        [
            [make_row('aaa', 'SELECT 1', 1, 10**9), make_row('aaa', None, 2, 2 * 10**9)],
            [make_row('aaa', None, 2, 2 * 10**9)],
            [make_row('aaa', 'SELECT 1', 2, 2 * 10**9)],
            [make_row('aaa', None, 2, 2 * 10**9)],
            [make_row('aaa', 'SELECT 1', 3, 3 * 10**9)],
        ]
    )

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent,
        mock.patch.object(statement_metrics, '_get_statement_count'),
        mock.patch.object(statement_metrics, '_query_summary_per_statement', side_effect=rows_by_run),
    ):
        mock_agent.side_effect = obfuscate_sql

        assert statement_metrics._collect_per_statement_metrics([]) == []
        assert statement_metrics._collect_per_statement_metrics([]) == []
        run3 = statement_metrics._collect_per_statement_metrics([])
        assert statement_metrics._collect_per_statement_metrics([]) == []
        run5 = statement_metrics._collect_per_statement_metrics([])

    assert [(r['digest'], r['digest_text'], r['count_star'], r['sum_timer_wait']) for r in run3] == [
        ('aaa', 'SELECT 1', 1, 10**9)
    ]
    assert [(r['digest'], r['digest_text'], r['count_star'], r['sum_timer_wait']) for r in run5] == [
        ('aaa', 'SELECT 1', 1, 10**9)
    ]


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "input_cloud_metadata,output_cloud_metadata",
    [
        ({}, {}),
        (
            {
                'azure': {
                    'deployment_type': 'flexible_server',
                    'name': 'test-server.database.windows.net',
                },
            },
            {
                'azure': {
                    'deployment_type': 'flexible_server',
                    'name': 'test-server.database.windows.net',
                },
            },
        ),
        (
            {
                'azure': {
                    'deployment_type': 'flexible_server',
                    'fully_qualified_domain_name': 'test-server.database.windows.net',
                },
            },
            {
                'azure': {
                    'deployment_type': 'flexible_server',
                    'name': 'test-server.database.windows.net',
                },
            },
        ),
        (
            {
                'aws': {
                    'instance_endpoint': 'foo.aws.com',
                },
                'azure': {
                    'deployment_type': 'flexible_server',
                    'name': 'test-server.database.windows.net',
                },
            },
            {
                'aws': {
                    'instance_endpoint': 'foo.aws.com',
                },
                'azure': {
                    'deployment_type': 'flexible_server',
                    'name': 'test-server.database.windows.net',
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
def test_statement_metrics_cloud_metadata(
    aggregator, dd_run_check, dbm_instance, input_cloud_metadata, output_cloud_metadata, datadog_agent
):
    if input_cloud_metadata:
        for k, v in input_cloud_metadata.items():
            dbm_instance[k] = v
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    def run_query(q):
        with mysql_check._connect() as db:
            with closing(db.cursor()) as cursor:
                cursor.execute(q)

    query = "SELECT * FROM `testdb` . `users`"

    # Run a query
    run_query(query)
    dd_run_check(mysql_check)

    # Run the query and check a second time so statement metrics are computed from the previous run
    run_query(query)
    dd_run_check(mysql_check)

    events = aggregator.get_event_platform_events("dbm-metrics")
    assert len(events) == 1, "should produce exactly one metrics payload"
    event = events[0]

    assert event['host'] == 'stubbed.hostname'
    assert event['ddagentversion'] == datadog_agent.get_version()
    assert event['mysql_version'] == mysql_check.version.version + '+' + mysql_check.version.build
    assert event['mysql_flavor'] == mysql_check.version.flavor
    assert event['cloud_metadata'] == output_cloud_metadata, "wrong cloud_metadata"


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize("explain_strategy", ['PROCEDURE', 'FQ_PROCEDURE', 'STATEMENT', None])
@pytest.mark.parametrize(
    "schema,statement,expected_collection_errors,expected_statement_truncated",
    [
        (
            None,
            'select name as nam from testdb.users',
            None,
            StatementTruncationState.not_truncated.value,
        ),
        (
            'information_schema',
            'select * from testdb.users',
            [
                {
                    'strategy': 'PROCEDURE',
                    'code': 'database_error',
                    'message': "1044: Access denied for user 'dog'@'%' to database 'information_schema'",
                }
            ],
            StatementTruncationState.not_truncated.value,
        ),
        (
            'testdb',
            'select name as nam from users',
            [
                {
                    'strategy': 'FQ_PROCEDURE',
                    'code': 'database_error',
                    'message': "1146: Table 'datadog.users' doesn't exist",
                }
            ],
            StatementTruncationState.not_truncated.value,
        ),
        (
            'testdb',
            'SELECT {} FROM users where name=\'Johannes Chrysostomus Wolfgangus Theophilus Mozart\''.format(
                ", ".join("name as name{}".format(i) for i in range(244))
            ),
            [
                {
                    'strategy': None,
                    'code': 'query_truncated',
                    'message': 'truncated length: {}'.format(
                        4096
                        if MYSQL_VERSION_PARSED > parse_version('5.6') and environ.get('MYSQL_FLAVOR') != 'mariadb'
                        else 1024
                    ),
                }
            ],
            StatementTruncationState.truncated.value,
        ),
    ],
)
@pytest.mark.parametrize("aurora_replication_role", ["reader"])
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_samples_collect(
    aggregator,
    dd_run_check,
    dbm_instance,
    bob_conn,
    explain_strategy,
    schema,
    statement,
    expected_collection_errors,
    expected_statement_truncated,
    aurora_replication_role,
    caplog,
    datadog_agent,
):
    caplog.set_level(logging.INFO, logger="datadog_checks.mysql.collection_utils")
    caplog.set_level(logging.DEBUG, logger="datadog_checks")
    caplog.set_level(logging.DEBUG, logger="tests.test_mysql")
    # This prevents DBMAsync from skipping job executions, as a job should not be executed
    # more frequently than its collection period.
    dbm_instance['query_samples']['collection_interval'] = CLOSE_TO_ZERO_INTERVAL

    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    if explain_strategy:
        mysql_check.statement_samples._preferred_explain_strategies = [explain_strategy]

    with (
        mock.patch.object(
            mysql_check, '_get_aurora_replication_role', passthrough=True
        ) as m_get_aurora_replication_role,
        mock.patch(
            'datadog_checks.mysql.global_variables.GlobalVariables.is_aurora', new_callable=mock.PropertyMock
        ) as m_is_aurora,
    ):
        m_get_aurora_replication_role.return_value = None
        m_is_aurora.return_value = False
        if aurora_replication_role:
            m_is_aurora.return_value = True
            m_get_aurora_replication_role.return_value = aurora_replication_role

        logger.debug("running first check")
        dd_run_check(mysql_check)
        aggregator.reset()
        mysql_check.statement_samples._init_caches()

        # we deliberately want to keep the connection open for the duration of the test to ensure
        # the query remains in the events_statements_current and events_statements_history tables
        # it would be cleared out upon connection close otherwise
        with closing(bob_conn.cursor()) as cursor:
            # run the check once, then clear out all saved events
            # on the next check run it should only capture events since the last checkpoint
            if schema:
                cursor.execute("use {}".format(schema))
            cursor.execute(statement)
        logger.debug("running second check")
        mysql_check.check(dbm_instance)
        logger.debug("done second check")

    # server_uuid and cluster_uuid are only known once the check has run, so build the expected tags afterwards
    expected_tags = set(_expected_dbm_instance_tags(dbm_instance, mysql_check))
    expected_tags.add('dd.internal.resource:database_instance:stubbed.hostname')
    if aurora_replication_role:
        expected_tags.add("replication_role:" + aurora_replication_role)

    events = aggregator.get_event_platform_events("dbm-samples")

    for event in events:
        assert event['ddagentversion'] == datadog_agent.get_version()

    # Match against the statement itself if it's below the statement length limit or its truncated form which is
    # the first 1024/4096 bytes (depending on the mysql version) with the last 3 replaced by '...'
    expected_statement_prefix = (
        statement[:1021] + '...'
        if len(statement) > 1024
        and (MYSQL_VERSION_PARSED == parse_version('5.6') or environ.get('MYSQL_FLAVOR') == 'mariadb')
        else statement[:4093] + '...'
        if len(statement) > 4096
        else statement
    )

    matching = [e for e in events if expected_statement_prefix.startswith(e['db']['statement'])]
    assert len(matching) > 0, "should have collected an event"

    with_plans = [e for e in matching if e['db']['plan']['definition'] is not None]
    if schema == 'testdb' and explain_strategy == 'FQ_PROCEDURE':
        # explain via the FQ_PROCEDURE will fail if a query contains non-fully-qualified tables because it will
        # default to the schema of the FQ_PROCEDURE, so in case of "select * from testdb" it'll try to do
        # "select start from datadog.testdb" which would be the wrong schema.
        assert not with_plans, "should not have collected any plans"
    elif schema == 'information_schema' and explain_strategy == 'PROCEDURE':
        # we can't create an explain_statement procedure in performance_schema so this is not expected to work
        assert not with_plans, "should not have collected any plans"
    elif not schema and explain_strategy == 'PROCEDURE':
        # if there is no default schema then we cannot use the non-fully-qualified procedure strategy
        assert not with_plans, "should not have collected any plans"
    elif expected_statement_truncated == StatementTruncationState.not_truncated.value:
        event = with_plans[0]
        assert 'query_block' in json.loads(event['db']['plan']['definition']), "invalid json execution plan"
        assert set(event['ddtags'].split(',')) == expected_tags

    # Validate the events to ensure we've provided an explanation for not providing an exec plan
    for event in matching:
        assert event['db']['query_truncated'] == expected_statement_truncated
        if event['db']['plan']['definition'] is None:
            assert event['db']['plan']['collection_errors'] == expected_collection_errors
        else:
            assert event['db']['plan']['collection_errors'] is None
        assert event['timestamp'] is not None
        assert time.time() - event['timestamp'] < 60  # ensure the timestamp is recent


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_samples_collect_raw_plan(aggregator, dd_run_check, dbm_instance, bob_conn, datadog_agent):
    """A raw plan event pairs with the plan of a statement and carries the literal values the plan hides."""
    dbm_instance['collect_raw_query_statement'] = {'enabled': True}
    dbm_instance['query_samples']['collection_interval'] = CLOSE_TO_ZERO_INTERVAL
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    statement = "SELECT id, age FROM testdb.users WHERE name = 'Bob'"

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', side_effect=obfuscate_sql_literals),
        mock.patch.object(datadog_agent, 'obfuscate_sql_exec_plan', side_effect=obfuscate_exec_plan_literals),
    ):
        dd_run_check(mysql_check)
        aggregator.reset()
        mysql_check.statement_samples._init_caches()
        # keep the connection open so the statement remains in events_statements_current
        with closing(bob_conn.cursor()) as cursor:
            cursor.execute(statement)
            dd_run_check(mysql_check)

    samples = aggregator.get_event_platform_events("dbm-samples")
    raw_plan_events = [e for e in samples if e['dbm_type'] == 'rqp' and e['db']['statement'] == statement]
    assert len(raw_plan_events) == 1
    raw_plan_event = raw_plan_events[0]
    plan_events = [
        e
        for e in samples
        if e['dbm_type'] == 'plan' and e['db']['query_signature'] == raw_plan_event['db']['query_signature']
    ]
    assert len(plan_events) == 1
    plan_event = plan_events[0]

    assert 'Bob' not in to_json(plan_event)
    # the plan conditions hold the literal values, e.g. `attached_condition` on MySQL
    assert 'Bob' in raw_plan_event['db']['plan']['definition']
    assert raw_plan_event['db']['plan']['raw_signature'] == plan_event['db']['plan']['raw_signature']
    assert 'raw_query_statement:enabled' in plan_event['ddtags'].split(',')


def _plan_sample_row(sql_text, digest_text):
    return {
        'current_schema': 'testdb',
        'sql_text': sql_text,
        'digest_text': digest_text,
        'timer_wait_ns': 12.9,
        'end_event_id': None,
        'processlist_host': 'localhost',
    }


RAW_PLAN = to_json(
    {'query_block': {'table': {'table_name': 'users', 'attached_condition': "(`users`.`name` = 'alice')"}}}
)


@pytest.mark.unit
@pytest.mark.parametrize(
    "enabled,sql_text,plan,expect_raw_plan",
    [
        pytest.param(True, "SELECT * FROM users WHERE name = 'alice'", RAW_PLAN, True, id='literal_values'),
        pytest.param(False, "SELECT * FROM users WHERE name = 'alice'", RAW_PLAN, False, id='disabled'),
        pytest.param(True, "SELECT * FROM users WHERE name = ?", RAW_PLAN, False, id='prepared_statement'),
        pytest.param(True, "SELECT * FROM users WHERE name = 'alice'", None, False, id='no_plan'),
    ],
)
def test_collect_plan_for_statement_raw_plan(dbm_instance, datadog_agent, enabled, sql_text, plan, expect_raw_plan):
    """
    A raw plan event only comes with a plan of a statement with literal values, both sharing the raw signature
    used to look up the raw plan. Without a raw plan event, the plan has no raw signature to look up.
    """
    dbm_instance['collect_raw_query_statement'] = {'enabled': enabled}
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    mysql_check.statement_samples._tags = []
    mysql_check.statement_samples._tags_str = ''
    row = _plan_sample_row(sql_text, "SELECT * FROM users WHERE name = ?")

    with (
        mock.patch.object(datadog_agent, 'obfuscate_sql', side_effect=obfuscate_sql_literals),
        mock.patch.object(datadog_agent, 'obfuscate_sql_exec_plan', side_effect=obfuscate_exec_plan_literals),
        mock.patch.object(mysql_check.statement_samples, '_get_connection'),
        mock.patch.object(mysql_check.statement_samples, '_explain_statement', return_value=(plan, [])),
    ):
        events = mysql_check.statement_samples._collect_plan_for_statement(row)

    plan_events = [e for e in events if e['dbm_type'] == 'plan']
    raw_plan_events = [e for e in events if e['dbm_type'] == 'rqp']
    assert len(plan_events) == 1
    plan_event = plan_events[0]
    assert 'alice' not in to_json(plan_event)
    if not expect_raw_plan:
        assert raw_plan_events == []
        assert 'raw_signature' not in plan_event['db']['plan']
        return
    assert len(raw_plan_events) == 1
    raw_plan_event = raw_plan_events[0]
    assert raw_plan_event['db']['statement'] == sql_text
    assert raw_plan_event['db']['plan']['definition'] == plan
    assert raw_plan_event['db']['plan']['raw_signature']
    assert raw_plan_event['db']['plan']['raw_signature'] == plan_event['db']['plan']['raw_signature']
    assert raw_plan_event['db']['plan']['raw_signature'] != plan_event['db']['plan']['signature']


@pytest.mark.parametrize(
    "statement,schema,expected_warnings",
    [
        (
            'SELECT 1',
            # Since information_schema doesn't have the explain_plan procedure, we should detect the config
            # error and emit a warning
            'information_schema',
            [
                "Unable to collect explain plans because the procedure 'explain_statement' is "
                "either undefined or not granted access to in schema 'information_schema'. "
                "See https://docs.datadoghq.com/database_monitoring/setup_mysql/troubleshooting#"
                "explain-plan-procedure-missing for more details: "
                "(1044) Access denied for user 'dog'@'%' to database 'information_schema'\n"
                "code=explain-plan-procedure-missing host=stubbed.hostname schema=information_schema",
            ],
        ),
        (
            # The missing table should make the explain plan fail without reporting a warning about the procedure
            # missing
            'SELECT * from missing_table',
            'testdb',
            [],
        ),
    ],
)
@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_missing_explain_procedure(dbm_instance, dd_run_check, aggregator, statement, schema, expected_warnings):
    # This feature is being deprecated, it's disabled here because otherwise this warning gets surfaced before the
    # explain procedure warning.
    dbm_instance['options']['extra_performance_metrics'] = False
    # Disable query samples to avoid interference from query samples getting picked up from db and triggering
    # explain plans
    dbm_instance['query_samples']['enabled'] = False
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    mysql_check.statement_samples._preferred_explain_strategies = ['PROCEDURE']
    mysql_check.statement_samples._tags = []
    mysql_check.statement_samples._tags_str = ''

    row = {
        'current_schema': schema,
        'sql_text': statement,
        'query': statement,
        'digest_text': statement,
        'now': time.time(),
        'uptime': '21466230',
        'timer_end': 3019558487284095384,
        'timer_wait_ns': 12.9,
        'end_event_id': None,
    }

    mysql_check.statement_samples._collect_plan_for_statement(row)
    dd_run_check(mysql_check)

    assert mysql_check.warnings == expected_warnings


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_performance_schema_disabled(dbm_instance, dd_run_check):
    # Disable query samples to avoid interference from queries from the db running explain plans
    # and isolate the fake row from it
    dbm_instance['options']['extra_performance_metrics'] = False
    dbm_instance['query_samples']['enabled'] = False
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    # Fake the performance schema being disabled to validate the reporting of a warning when this condition occurs
    mysql_check.global_variables._variables = {'performance_schema': 'OFF'}

    # Run this twice to confirm that duplicate warnings aren't added more than once
    mysql_check.statement_metrics.collect_per_statement_metrics()
    mysql_check.statement_metrics.collect_per_statement_metrics()

    # Run the check only so that recorded warnings are actually added
    dd_run_check(mysql_check)

    assert mysql_check.warnings == [
        'Unable to collect statement metrics because the performance schema is disabled. See '
        'https://docs.datadoghq.com/database_monitoring/setup_mysql/troubleshooting#performance-schema-not-enabled '
        'for more details\n'
        'code=performance-schema-not-enabled host=stubbed.hostname'
    ]

    # as we faked the performance schema being disabled, running the check should restore the flag to True
    # this is to "simulate" enabling performance schema without restarting the agent
    # as the next check run will update the flag
    assert mysql_check.global_variables.performance_schema_enabled is True

    # clear the warnings and rerun collect_per_statement_metrics
    mysql_check.warnings.clear()
    mysql_check.statement_metrics.collect_per_statement_metrics()
    mysql_check.statement_metrics.collect_per_statement_metrics()
    dd_run_check(mysql_check)
    assert mysql_check.warnings == []


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_time_instrumentation_disabled(dbm_instance, dd_run_check):
    # Disable query samples initially to avoid interference
    dbm_instance['options']['extra_performance_metrics'] = False
    dbm_instance['query_samples']['enabled'] = True
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    # Mock the time instrumentation check to return False
    with mock.patch.object(mysql_check.statement_samples, '_is_time_instrumentation_enabled', return_value=False):
        # Run this twice to confirm that duplicate warnings aren't added more than once
        mysql_check.statement_samples._collect_statement_samples()
        mysql_check.statement_samples._collect_statement_samples()

        # Run the check only so that recorded warnings are actually added
        dd_run_check(mysql_check)

        assert mysql_check.warnings == [
            'Cannot collect statement samples as time instrumentation is not enabled for statement events. '
            'Enable time instrumentation by setting TIMED = YES for statement instruments in '
            'performance_schema.setup_instruments. See https://docs.datadoghq.com/database_monitoring/setup_mysql/'
            'troubleshooting/#events-statements-time-instrumentation-not-enabled for more details.\n'
            'code=events-statements-time-instrumentation-not-enabled host=stubbed.hostname'
        ]

    # clear the warnings and rerun with time instrumentation enabled
    mysql_check.warnings.clear()
    mysql_check.statement_samples._collect_statement_samples()
    mysql_check.statement_samples._collect_statement_samples()
    dd_run_check(mysql_check)
    # Should have no warnings when time instrumentation is enabled
    assert mysql_check.warnings == []


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "metadata,expected_metadata_payload",
    [
        (
            {'tables_csv': 'information_schema', 'commands': ['SELECT'], 'comments': ['-- Test comment']},
            {'tables': ['information_schema'], 'commands': ['SELECT'], 'comments': ['-- Test comment']},
        ),
        (
            {'tables_csv': '', 'commands': None, 'comments': None},
            {'tables': None, 'commands': None, 'comments': None},
        ),
    ],
)
def test_statement_metadata(
    aggregator, dd_run_check, dbm_instance, datadog_agent, metadata, expected_metadata_payload, root_conn
):
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    test_query = '''
    -- Test comment
    select * from information_schema.processlist where state in (\'starting\')
    '''
    query_signature = '94caeb4c54f97849'
    normalized_query = 'SELECT * FROM `information_schema` . `processlist` where state in ( ? )'

    def obfuscate_sql(query, options=None):
        if 'WHERE `state`' in query:
            return json.dumps({'query': normalized_query, 'metadata': metadata})
        return json.dumps({'query': query, 'metadata': metadata})

    def run_query(q):
        with closing(root_conn.cursor()) as cursor:
            cursor.execute(q)

    # Execute the query with the mocked obfuscate_sql. The result should produce an event payload with the metadata.
    with mock.patch.object(datadog_agent, 'obfuscate_sql', passthrough=True) as mock_agent:
        mock_agent.side_effect = obfuscate_sql
        run_query(test_query)
        dd_run_check(mysql_check)
        run_query(test_query)
        dd_run_check(mysql_check)

    samples = aggregator.get_event_platform_events("dbm-samples")
    matching = [s for s in samples if s['db']['query_signature'] == query_signature and s.get('dbm_type') != 'fqt']
    assert len(matching) == 1
    sample = matching[0]
    assert sample['db']['metadata']['tables'] == expected_metadata_payload['tables']
    assert sample['db']['metadata']['commands'] == expected_metadata_payload['commands']
    assert sample['db']['metadata']['comments'] == expected_metadata_payload['comments']

    fqt_samples = [s for s in samples if s['db']['query_signature'] == query_signature and s.get('dbm_type') == 'fqt']
    assert len(fqt_samples) == 1
    fqt = fqt_samples[0]
    assert fqt['db']['metadata']['tables'] == expected_metadata_payload['tables']
    assert fqt['db']['metadata']['commands'] == expected_metadata_payload['commands']

    metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert len(metrics) == 1
    metric = metrics[0]
    matching_metrics = [m for m in metric['mysql_rows'] if m['query_signature'] == query_signature]
    assert len(matching_metrics) == 1
    metric = matching_metrics[0]
    assert metric['dd_tables'] == expected_metadata_payload['tables']
    assert metric['dd_commands'] == expected_metadata_payload['commands']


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
    aggregator, dd_run_check, dbm_instance, datadog_agent, reported_hostname, expected_hostname
):
    dbm_instance['reported_hostname'] = reported_hostname
    # This prevents DBMAsync from skipping job executions, as a job should not be executed
    # more frequently than its collection period.
    dbm_instance['query_samples']['collection_interval'] = CLOSE_TO_ZERO_INTERVAL
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    dd_run_check(mysql_check)
    dd_run_check(mysql_check)

    samples = aggregator.get_event_platform_events("dbm-samples")
    assert samples, "should have at least one sample"
    assert samples[0]['host'] == expected_hostname

    fqt_samples = [s for s in samples if s.get('dbm_type') == 'fqt']
    assert fqt_samples, "should have at least one fqt sample"
    assert fqt_samples[0]['host'] == expected_hostname

    metrics = aggregator.get_event_platform_events("dbm-metrics")
    assert metrics, "should have at least one metric"
    assert metrics[0]['host'] == expected_hostname


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "current_schema,sql_text,optimal_strategy_cached,attempt_count,total_error_count,db_error_count",
    [
        # if there is no default schema then we have only two possible strategies as the PROCEDURE strategy requires
        # a default schema, so (3*2=6)
        (None, 'select * from fake_table', True, 3, 6, 2),
        (None, 'select * from fake_table', False, 3, 6, 6),
        # if there is a default schema then we'll try all three possible strategies (3*3 = 9)
        ('testdb', 'select * from fake_table', True, 3, 9, 3),
        ('testdb', 'select * from fake_table', False, 3, 9, 9),
        # if there is an issue accessing the schema then we won't event attempt to explain the query and schema error
        # will be cached so we won't try to re-access the schema, therefore there will be only one database error.
        ('invalid_schema', 'select * from fake_table', False, 3, 3, 1),
    ],
)
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_samples_failed_explain_handling(
    aggregator,
    dd_run_check,
    dbm_instance,
    current_schema,
    sql_text,
    optimal_strategy_cached,
    attempt_count,
    total_error_count,
    db_error_count,
):
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    dd_run_check(mysql_check)

    total_error_states = []
    with mysql_check.statement_samples._get_connection() as db, closing(db.cursor()) as cursor:
        if optimal_strategy_cached:
            # run a query in that schema which we know will succeed to ensure the optimal strategy is cached
            _, error_states = mysql_check.statement_samples._explain_statement(
                cursor, DEFAULT_FQ_SUCCESS_QUERY, current_schema, DEFAULT_FQ_SUCCESS_QUERY, DEFAULT_FQ_SUCCESS_QUERY
            )
            assert not error_states
        else:
            # reset all internal caches to make sure there is no previously cached strategy
            mysql_check.statement_samples._init_caches()

        aggregator.reset()

        for _ in range(attempt_count):
            _, error_states = mysql_check.statement_samples._explain_statement(
                cursor, sql_text, current_schema, sql_text, sql_text
            )
            total_error_states.extend(error_states)

    assert len(total_error_states) == total_error_count
    aggregator.assert_metric("dd.mysql.db.error", value=db_error_count)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_samples_main_collection_rate_limit(aggregator, dd_run_check, dbm_instance):
    # test rate limiting of the main collection loop
    collection_interval = 0.2
    dbm_instance['query_samples']['collection_interval'] = collection_interval
    dbm_instance['query_samples']['run_sync'] = False
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    dd_run_check(mysql_check)
    sleep_time = 1
    time.sleep(sleep_time)
    max_collections = int(1 / collection_interval * sleep_time) + 1
    mysql_check.cancel()
    metrics = aggregator.metrics("dd.mysql.collect_statement_samples.time")
    assert max_collections / 2.0 <= len(metrics) <= max_collections


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_samples_unique_plans_rate_limits(aggregator, dd_run_check, bob_conn, dbm_instance):
    # test unique sample ingestion rate limiting
    cache_max_size = 20
    dbm_instance['query_samples']['run_sync'] = True
    dbm_instance['query_samples']['seen_samples_cache_maxsize'] = cache_max_size
    # samples_per_hour_per_query set very low so that within this test we will have at most one sample per
    # (query, plan)
    dbm_instance['query_samples']['samples_per_hour_per_query'] = 1
    dbm_instance['query_samples']['collection_interval'] = 1.0 / 100
    query_template = "select {} from testdb.users where name = 'hello'"
    # queries that have different numbers of columns are considered different queries
    # i.e. "SELECT city, city FROM persons where city= 'hello'"
    queries = [query_template.format(','.join(["name"] * i)) for i in range(1, 20)]
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    with closing(bob_conn.cursor()) as cursor:
        for _ in range(3):
            # repeat the same set of queries multiple times to ensure we're testing the per-query TTL rate limit
            for q in queries:
                cursor.execute(q)
                dd_run_check(mysql_check)

    def _sample_key(e):
        return e['db']['query_signature'], e['db'].get('plan', {}).get('signature')

    dbm_samples = [e for e in aggregator.get_event_platform_events("dbm-samples") if e.get('dbm_type') != 'fqt']
    statement_counts = Counter(_sample_key(e) for e in dbm_samples)
    assert len(statement_counts) == cache_max_size, "expected to collect at {} unique statements".format(cache_max_size)

    for _, count in statement_counts.items():
        assert count == 1, "expected to collect exactly one sample per (query, plan)"

    # in addition to the test query, dbm_samples will also contain samples from other queries that the postgres
    # integration is running
    pattern = query_template.format("(name,?)+")
    matching = [e for e in dbm_samples if re.match(pattern, e['db']['statement'])]
    assert len(matching) > 0, "should have collected at least one matching event"


def _expected_dbm_instance_tags(dbm_instance, check):
    _tags = dbm_instance.get('tags', ()) + (
        'database_hostname:{}'.format('stubbed.hostname'),
        'database_instance:{}'.format('stubbed.hostname'),
        'server:{}'.format(common.HOST),
        'port:{}'.format(common.PORT),
        'dbms_flavor:{}'.format(MYSQL_FLAVOR.lower()),
    )
    if MYSQL_FLAVOR.lower() in ('mysql', 'percona'):
        _tags += ("server_uuid:{}".format(check.server_uuid),)
        if MYSQL_REPLICATION == 'classic':
            _tags += ('cluster_uuid:{}'.format(check.cluster_uuid),)
    return _tags


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_samples_invalid_explain_procedure(aggregator, dd_run_check, dbm_instance, bob_conn):
    dbm_instance['query_samples']['explain_procedure'] = 'hello'
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    dd_run_check(mysql_check)
    aggregator.assert_metric_has_tag_prefix("dd.mysql.query_samples.error", "error:explain-")


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    "events_statements_enable_procedure", ["datadog.enable_events_statements_consumers", "invalid_proc"]
)
@mock.patch.dict('os.environ', {'DDEV_SKIP_GENERIC_TAGS_CHECK': 'true'})
def test_statement_samples_enable_consumers(dd_run_check, dbm_instance, root_conn, events_statements_enable_procedure):
    dbm_instance['query_samples']['events_statements_enable_procedure'] = events_statements_enable_procedure
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    all_consumers = {'events_statements_current', 'events_statements_history', 'events_statements_history_long'}

    # deliberately disable one of the consumers
    consumer_to_disable = 'events_statements_history_long'
    with closing(root_conn.cursor()) as cursor:
        cursor.execute(
            "UPDATE performance_schema.setup_consumers SET enabled='NO'  WHERE name = '{}';".format(consumer_to_disable)
        )

    original_enabled_consumers = mysql_check.statement_samples._get_enabled_performance_schema_consumers()
    assert consumer_to_disable not in original_enabled_consumers

    dd_run_check(mysql_check)

    enabled_consumers = mysql_check.statement_samples._get_enabled_performance_schema_consumers()
    if events_statements_enable_procedure == "datadog.enable_events_statements_consumers":
        # ensure that the consumer was re-enabled by the check run
        assert enabled_consumers == all_consumers
    else:
        # the consumer should not have been re-enabled
        assert enabled_consumers == original_enabled_consumers


@pytest.mark.unit
def test_normalize_queries(dbm_instance):
    check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    # Test the general case with a valid schema, digest and digest_text
    assert check.statement_metrics._normalize_queries(
        [
            {
                'schema': 'network',
                'digest': '44e35cee979ba420eb49a8471f852bbe15b403c89742704817dfbaace0d99dbb',
                'digest_text': 'SELECT * from table where name = ?',
                'count': 41,
                'time': 66721400,
                'lock_time': 18298000,
            }
        ]
    ) == [
        {
            'digest': '44e35cee979ba420eb49a8471f852bbe15b403c89742704817dfbaace0d99dbb',
            'schema': 'network',
            'digest_text': 'SELECT * from table where name = ?',
            'query_signature': '761498b7d5f04d11',
            'dd_commands': None,
            'dd_comments': None,
            'dd_tables': None,
            'count': 41,
            'time': 66721400,
            'lock_time': 18298000,
        }
    ]

    # Test the case of null values for digest, schema and digest_text (which is what the row created when the table
    # is full returns)
    assert check.statement_metrics._normalize_queries(
        [
            {
                'digest': None,
                'schema': None,
                'digest_text': None,
                'count': 41,
                'time': 66721400,
                'lock_time': 18298000,
            }
        ]
    ) == [
        {
            'digest': None,
            'schema': None,
            'digest_text': None,
            'query_signature': None,
            'dd_commands': None,
            'dd_comments': None,
            'dd_tables': None,
            'count': 41,
            'time': 66721400,
            'lock_time': 18298000,
        }
    ]


@pytest.mark.unit
def test_normalize_queries_null_byte_log_does_not_raise(dbm_instance):
    """Logging a null-bearing query must not escape the obfuscation handler.

    The agent log binding raises ValueError on an embedded null. Logging the raw
    text turns that one row into a statement-metrics job crash.

    Obfuscation is forced to fail even though the helper strips embedded nulls
    before calling the agent. The handler still logs the original row, so a raw
    null in that warning must raise here the way the agent log binding would.
    """
    check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    def obfuscate_sql(query, options=None):
        raise ValueError('embedded null character')

    def warning(msg, *args, **kwargs):
        for arg in args:
            if isinstance(arg, str) and '\x00' in arg:
                raise ValueError('embedded null character')

    with (
        mock.patch('datadog_checks.base.utils.db.utils.datadog_agent.obfuscate_sql', side_effect=obfuscate_sql),
        mock.patch.object(check.statement_metrics.log, 'warning', side_effect=warning) as mocked_warning,
    ):
        rows = check.statement_metrics._normalize_queries(
            [
                {
                    'schema': 'network',
                    'digest': None,
                    'digest_text': "SELECT * from table where name = 'abc\x00def'",
                    'count': 41,
                    'time': 66721400,
                    'lock_time': 18298000,
                }
            ]
        )

    assert rows == []
    mocked_warning.assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize(
    "timer_end,now,uptime,expected_timestamp",
    [
        pytest.param(3019558487284095384, 1708025457, 100, 1711044915487, id="picoseconds not overflow"),
        pytest.param(3019558487284095384, 1708025457, 21466230, 1708025529560, id="picoseconds overflow"),
    ],
)
def test_statement_samples_calculate_timer_end(dbm_instance, timer_end, now, uptime, expected_timestamp):
    check = MySql(common.CHECK_NAME, {}, [dbm_instance])
    row = {
        'timer_end': timer_end,
        'now': now,
        'uptime': uptime,
    }
    assert check.statement_samples._calculate_timer_end(row) == expected_timestamp


@pytest.mark.unit
@pytest.mark.parametrize(
    "end_event_id,timer_end,uptime,event_timestamp_offset,window_seconds,expected_result",
    [
        # Test case 1: Event timestamp is within the window (should return False)
        pytest.param(123, 3019558487284095384, 21466230, 5000, 60, False, id="within_window"),
        # Test case 2: Event timestamp is outside the window (should return True)
        pytest.param(123, 3019558487284095384, 21466230, 65000, 60, True, id="outside_window"),
        # Test case 3: No end_event_id (should return False)
        pytest.param(None, 3019558487284095384, 21466230, 65000, 60, False, id="no_end_event_id"),
        # Test case 4: Event timestamp is before query end time (should return False)
        pytest.param(123, 3019558487284095384, 21466230, -5000, 60, False, id="before_query_end"),
        # Test case 5: Edge case - exactly at window boundary (should return True)
        pytest.param(123, 3019558487284095384, 21466230, 60000, 60, False, id="at_window_boundary"),
    ],
)
def test_has_sampled_since_completion(
    dbm_instance, end_event_id, timer_end, uptime, event_timestamp_offset, window_seconds, expected_result
):
    """Test the _has_sampled_since_completion method with various scenarios."""
    mysql_check = MySql(common.CHECK_NAME, {}, [dbm_instance])

    now = 1708025457

    # Create a mock row with the provided parameters
    row = {
        'end_event_id': end_event_id,
        'timer_end': timer_end,
        'now': now,
        'uptime': uptime,
    }

    # Calculate the query end time
    query_end_time = mysql_check.statement_samples._calculate_timer_end(row)

    # Set the window size
    mysql_check.statement_samples._seen_samples_ratelimiter = RateLimitingTTLCache(
        maxsize=10000,
        ttl=window_seconds,
    )

    # Calculate event timestamp based on offset from query end time
    event_timestamp = query_end_time + event_timestamp_offset

    assert mysql_check.statement_samples._has_sampled_since_completion(row, event_timestamp) == expected_result


@pytest.mark.unit
@pytest.mark.parametrize('schema', ['appdb', None], ids=['use_schema', 'explain'])
def test_statement_samples_reraises_connection_error(dbm_instance, schema):
    check = mock.Mock(_get_debug_tags=mock.Mock(return_value=[]))
    samples = MySQLStatementSamples(check, MySQLConfig(dbm_instance, {}))
    samples._tags = []
    cursor = mock.Mock(connection=mock.Mock(open=True))
    cursor.execute.side_effect = pymysql.err.OperationalError(2014, 'Commands out of sync')

    with pytest.raises(pymysql.err.OperationalError):
        samples._explain_statement(cursor, 'SELECT 1', schema, 'SELECT ?', 'sig1')

    assert cursor.execute.call_count == 1
