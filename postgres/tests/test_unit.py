# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
import copy
import gc
import weakref
from collections.abc import Callable
from itertools import groupby
from typing import Any

import mock
import psycopg
import pytest
from pytest import fail

from datadog_checks.postgres import PostgreSql, util
from datadog_checks.postgres.schemas import PostgresSchemaCollector, _strip_indentation
from datadog_checks.postgres.statements import PostgresStatementMetrics
from datadog_checks.postgres.statements_v2 import PostgresStatementMetricsV2
from datadog_checks.postgres.version_utils import PostgresVersion

pytestmark = pytest.mark.unit


def test_get_instance_metrics_lt_92(integration_check, pg_instance):
    """
    check output when 9.2+
    """
    pg_instance['collect_database_size_metrics'] = False
    check = integration_check(pg_instance)

    res = check.metrics_cache.get_instance_metrics(PostgresVersion(9, 1, 0))
    assert res['metrics'] == dict(util.COMMON_METRICS, **util.DBM_MIGRATED_METRICS)


def test_get_instance_metrics_92(integration_check, pg_instance):
    """
    check output when <9.2
    """
    pg_instance['collect_database_size_metrics'] = False
    check = integration_check(pg_instance)

    res = check.metrics_cache.get_instance_metrics(PostgresVersion(9, 2, 0))
    c_metrics = dict(util.COMMON_METRICS, **util.DBM_MIGRATED_METRICS)
    assert res['metrics'] == dict(c_metrics, **util.NEWER_92_METRICS)


def test_get_instance_metrics_state(integration_check, pg_instance):
    """
    Ensure data is consistent when the function is called more than once
    """
    pg_instance['collect_database_size_metrics'] = False
    check = integration_check(pg_instance)

    res = check.metrics_cache.get_instance_metrics(PostgresVersion(9, 2, 0))
    c_metrics = dict(util.COMMON_METRICS, **util.DBM_MIGRATED_METRICS)
    assert res['metrics'] == dict(c_metrics, **util.NEWER_92_METRICS)

    res = check.metrics_cache.get_instance_metrics('foo')  # metrics were cached so this shouldn't be called
    assert res['metrics'] == dict(c_metrics, **util.NEWER_92_METRICS)


def test_get_instance_metrics_database_size_metrics(integration_check, pg_instance):
    """
    Test the function behaves correctly when `database_size_metrics` is passed
    """
    pg_instance['collect_default_database'] = True
    pg_instance['collect_database_size_metrics'] = False
    check = integration_check(pg_instance)

    expected = util.COMMON_METRICS
    expected.update(util.DBM_MIGRATED_METRICS)
    expected.update(util.NEWER_92_METRICS)
    expected.update(util.DATABASE_SIZE_METRICS)
    res = check.metrics_cache.get_instance_metrics(PostgresVersion(9, 2, 0))
    assert res['metrics'] == expected


@pytest.mark.parametrize("collect_default_database", [True, False])
def test_get_instance_with_default(pg_instance, collect_default_database, integration_check):
    """
    Test the contents of the query string with different `collect_default_database` values
    """
    pg_instance['collect_default_database'] = collect_default_database
    if not collect_default_database:
        pg_instance['ignore_databases'] = ['postgres']
    check = integration_check(pg_instance)
    check.version = PostgresVersion(9, 2, 0)
    res = check.metrics_cache.get_instance_metrics(check.version)
    dbfilter = " AND psd.datname not ilike 'postgres'"
    if collect_default_database:
        assert dbfilter not in res['query']
    else:
        assert dbfilter in res['query']


@pytest.mark.parametrize(
    'version_num, raw_version, params',
    [
        (90602, '9.6.2', {'version.major': '9', 'version.minor': '6', 'version.patch': '2'}),
        (100000, '10.0', {'version.major': '10', 'version.minor': '0', 'version.patch': '0'}),
        (110000, '11beta3', {'version.major': '11', 'version.minor': '0', 'version.patch': '0'}),
        (110022, '11.22-rds.20241121', {'version.major': '11', 'version.minor': '22', 'version.patch': '0'}),
        (
            160002,
            '16.2 (Debian 16.2-1.pgdg120+2)',
            {'version.major': '16', 'version.minor': '2', 'version.patch': '0'},
        ),
    ],
)
def test_version_metadata(check, version_num, raw_version, params):
    check.check_id = 'test:123'
    check._version_utils.get_version_info = mock.MagicMock(return_value=(version_num, raw_version))
    check.db = mock.MagicMock()
    with mock.patch('datadog_checks.base.stubs.datadog_agent.set_check_metadata') as m:
        check.load_version()
        for name, value in params.items():
            m.assert_any_call('test:123', name, value)
        m.assert_any_call('test:123', 'version.scheme', 'semver')
        m.assert_any_call('test:123', 'version.raw', raw_version)


@pytest.mark.parametrize(
    'test_case',
    [
        ('any_hostname'),
    ],
)
def test_resolved_hostname_metadata(check, test_case):
    check.check_id = 'test:123'
    with mock.patch('datadog_checks.base.stubs.datadog_agent.set_check_metadata') as m:
        check.set_metadata('resolved_hostname', test_case)
        m.assert_any_call('test:123', 'resolved_hostname', test_case)


def test_query_timeout_connection_string(aggregator, integration_check, pg_instance):
    pg_instance['password'] = ''
    pg_instance['query_timeout'] = 1000

    check = integration_check(pg_instance)
    try:
        check.db_pool.get_connection(pg_instance['dbname'])
    except psycopg.ProgrammingError as e:
        fail(str(e))
    except psycopg.OperationalError:
        # could not connect to server because there is no server running
        pass


@pytest.mark.parametrize(
    'disable_generic_tags, expected_tags',
    [
        (
            True,
            {
                'db:datadog_test',
                'port:5432',
                'foo:bar',
                'dd.internal.resource:database_instance:stubbed.hostname',
                'database_hostname:stubbed.hostname',
                'database_instance:stubbed.hostname',
            },
        ),
        (
            False,
            {
                'db:datadog_test',
                'foo:bar',
                'port:5432',
                'server:localhost',
                'dd.internal.resource:database_instance:stubbed.hostname',
                'database_hostname:stubbed.hostname',
                'database_instance:stubbed.hostname',
            },
        ),
    ],
)
def test_server_tag_(disable_generic_tags, expected_tags, pg_instance, integration_check):
    instance = copy.deepcopy(pg_instance)
    instance['disable_generic_tags'] = disable_generic_tags
    check = integration_check(instance)
    assert set(check.tags) == expected_tags


@pytest.mark.parametrize(
    'disable_generic_tags, expected_hostname', [(True, 'resolved.hostname'), (False, 'resolved.hostname')]
)
def test_resolved_hostname(disable_generic_tags, expected_hostname, pg_instance, integration_check):
    instance = copy.deepcopy(pg_instance)
    instance['disable_generic_tags'] = disable_generic_tags

    with mock.patch(
        'datadog_checks.postgres.PostgreSql.resolve_db_host', return_value='resolved.hostname'
    ) as resolve_db_host_mock:
        check = integration_check(instance)
        assert check.resolved_hostname == expected_hostname
        assert resolve_db_host_mock.called is True


@pytest.mark.parametrize(
    'template, expected, tags',
    [
        ('$resolved_hostname', 'stubbed.hostname', ['env:prod']),
        ('$env-$resolved_hostname:$port', 'prod-stubbed.hostname:5432', ['env:prod', 'port:1']),
        ('$env-$resolved_hostname', 'prod-stubbed.hostname', ['env:prod']),
        ('$env-$resolved_hostname', '$env-stubbed.hostname', []),
        ('$env-$resolved_hostname', 'prod,staging-stubbed.hostname', ['env:prod', 'env:staging']),
    ],
)
def test_database_identifier(pg_instance, template, expected, tags, integration_check):
    """
    Test functionality of calculating database_identifier
    """

    pg_instance['database_identifier'] = {'template': template}
    pg_instance['tags'] = tags
    check = integration_check(pg_instance)
    assert check.database_identifier == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "query,expected_trimmed_query",
    [
        ("SELECT * FROM pg_settings WHERE name = $1", "SELECT * FROM pg_settings WHERE name = $1"),
        ("SELECT * FROM pg_settings; DELETE FROM pg_settings;", "SELECT * FROM pg_settings; DELETE FROM pg_settings;"),
        ("SET search_path TO 'my_schema', public; SELECT * FROM pg_settings", "SELECT * FROM pg_settings"),
        ("SET TIME ZONE 'Europe/Rome'; SELECT * FROM pg_settings", "SELECT * FROM pg_settings"),
        (
            "SET LOCAL request_id = 1234; SET LOCAL hostname TO 'Bob''s Laptop'; SELECT * FROM pg_settings",
            "SELECT * FROM pg_settings",
        ),
        ("SET LONG;" * 1024 + "SELECT *;", "SELECT *;"),
        ("SET " + "'quotable'" * 1024 + "; SELECT *;", "SELECT *;"),
        ("SET 'l" + "o" * 1024 + "ng'; SELECT *;", "SELECT *;"),
        (" /** pl/pgsql **/ SET 'comment'; SELECT *;", "SELECT *;"),
        ("this isn't SQL", "this isn't SQL"),
        (
            "SET SESSION min_wal_size = 14400; "
            + "SET LOCAL wal_buffers TO 2048; "
            + "/* testing id 1234 */ set send_abort_for_kill TO 'stderr'; "
            + "set id = case when (false) and ((((cast(null as box) ~= cast(null as box)) "
            + "or (cast(null as point) <@ cast(null as line))) or (public.my table",
            "set id = case when (false) and ((((cast(null as box) ~= cast(null as box)) "
            + "or (cast(null as point) <@ cast(null as line))) or (public.my table",
        ),
        ("", ""),
    ],
)
def test_trim_set_stmts(query, expected_trimmed_query):
    trimmed_query = util.trim_leading_set_stmts(query)
    assert trimmed_query == expected_trimmed_query


@pytest.mark.unit
@pytest.mark.parametrize(
    'intervals, expected',
    [
        pytest.param((600, 600, 600, 3600), 600, id='all-multiples-of-min'),
        pytest.param((600, 600, 600, 4500), 300, id='min-not-equal-to-gcd'),
        pytest.param((600,), 600, id='single-interval'),
        pytest.param((600, 0, 3600), 600, id='zero-does-not-constrain-gcd'),
        pytest.param((600.0, 3600.0), 600, id='float-inputs-cast-to-int'),
        pytest.param((900, 1500), 300, id='gcd-smaller-than-any-input'),
    ],
)
def test_collection_interval_gcd(intervals, expected):
    assert util.collection_interval_gcd(*intervals) == expected


@pytest.mark.unit
def test_metadata_job_ticks_at_gcd_of_all_sub_intervals(pg_instance):
    """
    Each metadata sub-collector gates itself on its own interval, which only yields the configured
    cadence if the loop ticks at the GCD of every sub-interval. A tick coarser than that -- because
    the GCD is computed over only some of the intervals, or not at all -- silently delays whichever
    collector has the shortest interval.
    """
    pg_instance['dbm'] = True
    pg_instance['collect_settings'] = {'enabled': True, 'collection_interval': 600}
    pg_instance['collect_schemas'] = {'enabled': True, 'collection_interval': 700}
    pg_instance['collect_column_statistics'] = {'enabled': True, 'collection_interval': 800}

    check = PostgreSql('postgres', {}, [pg_instance])

    assert check.metadata_samples.collection_interval == 100


@pytest.mark.unit
@pytest.mark.parametrize(
    'exclude_hostname, expected_hostname',
    [
        (False, 'resolved.hostname'),
        (True, None),
    ],
)
def test_debug_stats_kwargs_respects_exclude_hostname(
    integration_check, pg_instance, exclude_hostname, expected_hostname
):
    pg_instance['exclude_hostname'] = exclude_hostname
    with mock.patch('datadog_checks.postgres.PostgreSql.resolve_db_host', return_value='resolved.hostname'):
        check = integration_check(pg_instance)
    assert check.debug_stats_kwargs()['hostname'] == expected_hostname


@pytest.mark.unit
def test_get_databases_autodiscovery_uses_parameterized_queries(pg_instance, integration_check):
    """Database names from autodiscovery must be bound as query parameters, not formatted into SQL."""
    pg_instance['collect_schemas'] = {'enabled': True}
    check = integration_check(pg_instance)
    collector = PostgresSchemaCollector(check)

    db_names = ['postgres', "x') OR 1=1--", 'dogs']

    execute_calls = []
    mock_cursor = mock.MagicMock()
    mock_cursor.execute.side_effect = lambda q, p=None: execute_calls.append((q, p))
    mock_cursor.fetchall.return_value = []

    mock_conn = mock.MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    mock_main_db = mock.MagicMock()
    mock_main_db.__enter__.return_value = mock_conn

    check.autodiscovery = mock.MagicMock()
    check.autodiscovery.get_items.return_value = db_names

    with mock.patch.object(check, '_get_main_db', return_value=mock_main_db):
        collector._get_databases()

    assert len(execute_calls) == 1
    query, params = execute_calls[0]

    for name in db_names:
        assert name not in query, f"Database name {name!r} must not appear in the SQL string"

    assert all(name in params for name in db_names), "All database names must be present in query parameters"
    assert query.count('%s') == len(params), "Number of placeholders must equal number of parameters"


@pytest.mark.unit
@pytest.mark.parametrize(
    'query, expected',
    [
        pytest.param(
            "    SELECT 1\n        FROM pg_class\n    WHERE oid = 1",
            "SELECT 1\nFROM pg_class\nWHERE oid = 1",
            id='strips-leading-indentation',
        ),
        pytest.param(
            "    SELECT nspname FROM pg_namespace\n    WHERE nspowner::regrole::text NOT IN ('team  owner', 'a\tb')",
            "SELECT nspname FROM pg_namespace\nWHERE nspowner::regrole::text NOT IN ('team  owner', 'a\tb')",
            id='preserves-internal-whitespace-in-literals',
        ),
        pytest.param(
            "    SELECT 1 -- trailing comment\n    FROM pg_class",
            "SELECT 1 -- trailing comment\nFROM pg_class",
            id='preserves-newlines-for-line-comments',
        ),
    ],
)
def test_strip_indentation(query: str, expected: str):
    assert _strip_indentation(query) == expected


@pytest.mark.unit
def test_ignore_schemas_owned_by_uses_parameterized_queries(
    pg_instance: dict[str, Any], integration_check: Callable[..., PostgreSql]
):
    """Configured owner names must be bound as parameters so indentation stripping cannot mutate them."""
    owners = ['rds_superuser', '"team\n  owner"', "x') OR 1=1--"]
    pg_instance['collect_schemas'] = {'enabled': True}
    pg_instance['ignore_schemas_owned_by'] = owners
    check = integration_check(pg_instance)
    check.version = PostgresVersion(14, 0, 0)
    collector = PostgresSchemaCollector(check)

    execute_calls = []
    mock_cursor = mock.MagicMock()
    mock_cursor.execute.side_effect = lambda q, p=None: execute_calls.append((q, p))

    mock_conn = mock.MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_conn.transaction.return_value.__enter__.return_value = None

    conn_cm = mock.MagicMock()
    conn_cm.__enter__.return_value = mock_conn

    with mock.patch.object(check.db_pool, 'get_connection', return_value=conn_cm):
        with collector._get_cursor('datadog_test'):
            pass

    assert len(execute_calls) == 2
    query, params = execute_calls[1]

    for owner in owners:
        assert owner not in query, f"Owner {owner!r} must not appear in the SQL string"

    assert params == owners
    assert query.count('%s') == len(params)


@pytest.mark.unit
def test_get_databases_filters_templates_via_datistemplate(pg_instance, integration_check):
    """Schema discovery filters template databases by catalog flag rather than name prefix."""
    pg_instance['collect_schemas'] = {'enabled': True, 'exclude_databases': []}
    check = integration_check(pg_instance)
    collector = PostgresSchemaCollector(check)

    execute_calls = []
    mock_cursor = mock.MagicMock()
    mock_cursor.execute.side_effect = lambda q, p=None: execute_calls.append((q, p))
    mock_cursor.fetchall.return_value = []

    mock_conn = mock.MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_main_db = mock.MagicMock()
    mock_main_db.__enter__.return_value = mock_conn

    with mock.patch.object(check, '_get_main_db', return_value=mock_main_db):
        collector._get_databases()

    assert len(execute_calls) == 1
    query, _ = execute_calls[0]
    assert 'NOT db.datistemplate' in query


@pytest.mark.unit
def test_run_explain_uses_parameterized_statement(pg_instance, integration_check):
    """Statements passed to the explain function must be bound as parameters, not interpolated into SQL."""
    pg_instance['dbm'] = True
    pg_instance['query_samples'] = {'enabled': True}
    check = integration_check(pg_instance)
    check._resolved_hostname = 'test.host'

    statement = "SELECT 1$stmt$) UNION ALL SELECT current_user--"

    execute_calls = []
    mock_cursor = mock.MagicMock()
    mock_cursor.execute.side_effect = lambda q, p=None, **kw: execute_calls.append((q, p))
    mock_cursor.fetchone.return_value = ([{"Plan": {}}],)

    mock_conn = mock.MagicMock()
    mock_conn.info.encoding.lower.return_value = 'utf-8'
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    conn_cm = mock.MagicMock()
    conn_cm.__enter__.return_value = mock_conn

    with mock.patch.object(check.db_pool, 'get_connection', return_value=conn_cm):
        with mock.patch.object(check, 'histogram'):
            check.statement_samples._run_explain('testdb', statement, statement)

    assert execute_calls, "Expected cursor.execute to be called"
    query, params = execute_calls[0]

    assert '$stmt$' not in query, "Dollar-quote tag must not appear in the SQL template"
    assert statement not in query, "Statement must not be interpolated into the SQL template"
    assert params == (statement,), "Statement must be passed as a bound parameter"


def test_new_connection_closes_conn_when_configure_raises(integration_check, pg_instance):
    """If _configure_connection raises after connect() succeeds, the connection must be closed."""
    check = integration_check(pg_instance)
    conn = mock.MagicMock()
    with mock.patch('datadog_checks.postgres.postgres.TokenAwareConnection.connect', return_value=conn):
        with mock.patch.object(check.db_pool, '_configure_connection', side_effect=psycopg.Error('SET failed')):
            with pytest.raises(psycopg.Error):
                check._new_connection(check._config.dbname)
    conn.close.assert_called_once()


def test_close_db_closes_open_connection(integration_check, pg_instance):
    check = integration_check(pg_instance)
    conn = mock.MagicMock()
    conn.closed = False
    check._db = conn

    check._close_db()

    conn.close.assert_called_once()
    assert check._db is None


def test_close_db_handles_already_closed_connection(integration_check, pg_instance):
    check = integration_check(pg_instance)
    conn = mock.MagicMock()
    conn.close.side_effect = Exception("already closed")
    check._db = conn

    check._close_db()

    assert check._db is None


def test_close_db_noop_when_no_connection(integration_check, pg_instance):
    check = integration_check(pg_instance)
    check._db = None

    check._close_db()

    assert check._db is None


def test_cancel_releases_check_resources(integration_check, pg_instance):
    """cancel() runs shutdown(), which releases everything the check holds for its lifetime."""
    check = integration_check(pg_instance)
    conn = mock.MagicMock()
    check._db = conn

    with mock.patch.object(check.db_pool, 'close_all', wraps=check.db_pool.close_all) as close_all:
        check.cancel()

    conn.close.assert_called_once()
    close_all.assert_called_once()
    assert check._db is None
    assert check._query_manager is None
    assert check.health is None


def test_check_gc_after_cancel(pg_instance):
    """Verify cancel() breaks all reference cycles so refcount alone reclaims the check.

    If this test fails, the assertion message lists the types still holding a
    reference to the check. To fix it:

    1. Identify the referrer type in the failure message (e.g. ``QueryManager``).
    2. Find which attribute on that object points back to the check (usually
       ``self.check`` or ``self._check``).
    3. Null that attribute in the check's ``shutdown()`` or in the relevant job's
       ``shutdown()``.
    4. If the referrer is a closure or ``functools.partial``, find the
       registration site and null or clear the container that holds it.
    """
    pg_instance['dbm'] = True
    pg_instance['query_samples'] = {'enabled': True, 'run_sync': True, 'collection_interval': 1}
    pg_instance['query_metrics'] = {'enabled': True, 'run_sync': True, 'collection_interval': 10}
    pg_instance['query_activity'] = {'enabled': True, 'collection_interval': 1}
    pg_instance['data_observability'] = {'enabled': True, 'run_sync': True, 'collection_interval': 1}
    pg_instance['collect_column_statistics'] = {'enabled': True, 'collection_interval': 60}

    check = PostgreSql('postgres', {}, [pg_instance])
    ref = weakref.ref(check)

    check.cancel()

    gc.collect()
    gc.disable()
    try:
        del check
        obj = ref()
        if obj is not None:
            import inspect

            referrers = [
                f"bound method {r.__qualname__}" if inspect.ismethod(r) else type(r).__name__
                for r in gc.get_referrers(obj)
            ]
            del obj
            fail(f"Check still alive after cancel() + del -- pinned by: {referrers}")
    finally:
        gc.enable()


@pytest.mark.parametrize(
    'dbm, data_observability_enabled, expected_jobs',
    [
        (False, False, []),
        (True, False, ['query-metrics', 'query-samples', 'database-metadata']),
        (False, True, ['database-metadata', 'data-observability']),
        (True, True, ['query-metrics', 'query-samples', 'database-metadata', 'data-observability']),
    ],
)
def test_async_job_registry_matches_config(pg_instance, dbm, data_observability_enabled, expected_jobs):
    """Only the jobs enabled by the instance config are built and registered."""
    pg_instance['dbm'] = dbm
    pg_instance['data_observability'] = {'enabled': data_observability_enabled}

    check = PostgreSql('postgres', {}, [pg_instance])

    registered = check._async_job_registry
    assert list(registered) == expected_jobs
    # Each attribute holds the registered job, or None when the config does not enable it.
    assert check.statement_metrics is registered.get('query-metrics')
    assert check.statement_samples is registered.get('query-samples')
    assert check.metadata_samples is registered.get('database-metadata')
    assert check.data_observability is registered.get('data-observability')


def test_initialize_statement_metrics_replaces_registered_job(pg_instance):
    """The incremental collector replaces the placeholder registered before the version was known."""
    pg_instance['dbm'] = True
    pg_instance['query_metrics'] = {'enabled': True, 'incremental_query_metrics': True}

    check = PostgreSql('postgres', {}, [pg_instance])
    assert isinstance(check._async_job_registry['query-metrics'], PostgresStatementMetrics)

    check.version = PostgresVersion(14, 0, 0)
    check._initialize_statement_metrics()

    assert isinstance(check.statement_metrics, PostgresStatementMetricsV2)
    assert check._async_job_registry['query-metrics'] is check.statement_metrics
    assert list(check._async_job_registry) == ['query-metrics', 'query-samples', 'database-metadata']


def test_initialize_statement_metrics_noop_without_dbm(pg_instance):
    """Without DBM there is no query metrics job to build."""
    pg_instance['dbm'] = False

    check = PostgreSql('postgres', {}, [pg_instance])
    check.version = PostgresVersion(14, 0, 0)
    check._initialize_statement_metrics()

    assert check.statement_metrics is None
    assert check._async_job_registry == {}


def test_collect_column_statistics_updates_timestamp_on_failure(pg_instance):
    pg_instance['dbm'] = True
    pg_instance['collect_column_statistics'] = {'enabled': True, 'collection_interval': 60}

    check = PostgreSql('postgres', {}, [pg_instance])
    metadata = check.metadata_samples
    metadata._tags_no_db = []

    with mock.patch.object(
        metadata._column_statistics_collector,
        'collect_column_statistics',
        side_effect=RuntimeError('boom'),
    ):
        before = metadata._last_column_statistics_query_time
        with pytest.raises(RuntimeError):
            metadata._collect_column_statistics()
        after = metadata._last_column_statistics_query_time

    assert after > before


def _autodiscovery_check(pg_instance, databases):
    """Build a check whose per-database connections record each `(dbname, query)` in `check.executed`."""
    pg_instance['reported_hostname'] = 'stubbed-host'
    check = PostgreSql('postgres', {}, [pg_instance])
    check.version = PostgresVersion(14, 0, 0)
    check.db = mock.MagicMock()
    check.db.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchall.return_value = []
    check.autodiscovery = mock.MagicMock()
    check.autodiscovery.get_items.return_value = databases

    check.executed = []

    def get_connection(dbname, persistent=False):
        pool_connection = mock.MagicMock()
        cursor = pool_connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.execute.side_effect = lambda query, *args: check.executed.append((dbname, query))
        cursor.fetchall.return_value = []
        return pool_connection

    check.db_pool = mock.MagicMock()
    check.db_pool.get_connection.side_effect = get_connection
    return check


def test_autodiscovery_visits_each_database_once(pg_instance):
    """
    All per-database queries for a database run in one contiguous block; interleaving databases lets
    the LRU pool cap evict and re-create each database's pool within a single check run.
    """
    pg_instance['relations'] = [{'relation_regex': '.*'}]
    pg_instance['collect_count_metrics'] = True
    check = _autodiscovery_check(pg_instance, ['db1', 'db2'])

    check._collect_stats([])

    acquired = [dbname for dbname, _ in check.executed]
    assert [dbname for dbname, _ in groupby(acquired)] == ['db1', 'db2'], "each database should be acquired once"


def test_autodiscovery_follows_refreshed_databases(pg_instance):
    """
    A dropped database must stop being queried and a new one must start being queried.
    Regression test for https://github.com/DataDog/integrations-core/issues/25598.
    """
    pg_instance['relations'] = [{'relation_regex': '.*'}]
    check = _autodiscovery_check(pg_instance, ['db1', 'db2'])
    check._collect_stats([])

    check.executed.clear()
    check.autodiscovery.get_items.return_value = ['db2', 'db3']
    check._collect_stats([])

    # `pg_relation_size(` only appears in the dynamic relation queries, not in the relation scopes.
    assert {dbname for dbname, query in check.executed if 'pg_relation_size(' in query} == {'db2', 'db3'}


def test_autodiscovery_collection_interval_applies_per_database(pg_instance):
    """A `collection_interval` query must run for every database, not only the first one visited."""
    pg_instance['dbm'] = True
    check = _autodiscovery_check(pg_instance, ['db1', 'db2'])

    check._collect_stats([])

    idle_tx_databases = [dbname for dbname, query in check.executed if "'idle in transaction'" in query]
    assert idle_tx_databases == ['db1', 'db2']


def test_autodiscovery_group_failure_does_not_skip_later_groups(pg_instance):
    """
    A group that raises for a database must not abort that database's remaining groups, otherwise
    one unreadable relation would silently drop the database's stat metrics too.
    """
    pg_instance['reported_hostname'] = 'stubbed-host'
    check = PostgreSql('postgres', {}, [pg_instance])
    check.autodiscovery = mock.MagicMock()
    check.autodiscovery.get_items.return_value = ['db1']
    collected = []

    def failing_group(dbname):
        raise psycopg.errors.InsufficientPrivilege('relation scope failed')

    check._collect_metric_autodiscovery(
        [
            ('_collect_relations_autodiscovery', failing_group),
            ('_collect_stat_autodiscovery', collected.append),
        ]
    )

    assert collected == ['db1']


@pytest.mark.parametrize(
    'version, sync_error_column',
    [
        pytest.param(PostgresVersion(15, 0, 0), 'sync_error_count', id='pg15'),
        pytest.param(PostgresVersion(18, 9, 0), 'sync_error_count', id='pg18'),
        pytest.param(PostgresVersion(19, 0, 0), 'sync_table_error_count', id='pg19'),
    ],
)
def test_stat_subscription_stats_query_matches_server_version(pg_instance, version, sync_error_column):
    """PG19 renamed `sync_error_count`; selecting the old name makes the whole query fail on PG19."""
    check = PostgreSql('postgres', {}, [pg_instance])
    check.version = version
    check.is_aurora = False

    queries = {query.name: query.query for query in check.dynamic_queries[0].queries}

    assert sync_error_column in queries['stat_subscription_stats_metrics']


@pytest.mark.parametrize(
    'dbstrict, ignore_databases, expect_not_template',
    [
        pytest.param(False, [], True, id='non-dbstrict-empty-ignore'),
        pytest.param(False, ['rdsadmin'], True, id='non-dbstrict-with-ignore'),
        pytest.param(True, [], False, id='dbstrict-omits-template-filter'),
        pytest.param(True, ['rdsadmin'], False, id='dbstrict-with-ignore'),
    ],
)
def test_dynamic_pg_stat_database_queries_filter_templates(
    pg_instance, dbstrict, ignore_databases, expect_not_template
):
    """Direct `pg_database` deadlock/conflict queries exclude template databases unless `dbstrict` is set."""
    pg_instance['dbstrict'] = dbstrict
    pg_instance['ignore_databases'] = ignore_databases
    check = PostgreSql('postgres', {}, [pg_instance])
    check.version = PostgresVersion(16, 0, 0)
    check.is_aurora = False

    queries = {query.name: query.query for query in check.dynamic_queries[0].queries}
    for name in ('pg_stat_database', 'pg_stat_database_conflicts'):
        assert 'FROM pg_catalog.pg_database' in queries[name]
        assert ('NOT datistemplate' in queries[name]) is expect_not_template
        for db in ignore_databases:
            assert f"datname not ilike '{db}'" in queries[name]


@pytest.mark.unit
@pytest.mark.parametrize(
    'dbstrict, dbname, ignore_databases, expected_where',
    [
        pytest.param(False, 'postgres', [], 'WHERE NOT datistemplate', id='non-dbstrict-empty-ignore'),
        pytest.param(
            False,
            'postgres',
            ['rdsadmin', "o'db"],
            "WHERE NOT datistemplate AND datname NOT IN ('rdsadmin', 'o''db')",
            id='non-dbstrict-with-ignore',
        ),
        pytest.param(
            True,
            'postgres',
            [],
            "WHERE (NOT datistemplate OR datname = 'postgres')",
            id='dbstrict-non-template-dbname',
        ),
        pytest.param(
            True,
            'template1',
            [],
            "WHERE (NOT datistemplate OR datname = 'template1')",
            id='dbstrict-template-dbname',
        ),
        pytest.param(
            True,
            "o'db",
            ['rdsadmin'],
            "WHERE (NOT datistemplate OR datname = 'o''db') AND datname NOT IN ('rdsadmin')",
            id='dbstrict-with-ignore-and-quote',
        ),
    ],
)
def test_connection_metrics_by_db_filters_templates(pg_instance, dbstrict, dbname, ignore_databases, expected_where):
    """`CONNECTION_METRICS_BY_DB` filters templates and only exempts the targeted `dbname` under `dbstrict`."""
    pg_instance['dbstrict'] = dbstrict
    pg_instance['dbname'] = dbname
    pg_instance['ignore_databases'] = ignore_databases
    check = PostgreSql('postgres', {}, [pg_instance])

    query = check._get_connection_metrics_by_db()['query']
    assert query.count('pg_stat_get_db_numbackends') == 1
    outer_where = query.split('FROM pg_catalog.pg_database', 1)[1]
    assert expected_where in outer_where


@pytest.mark.unit
@pytest.mark.parametrize(
    'dbstrict, ignore_databases, expect_template_filter',
    [
        pytest.param(False, [], True, id='non-dbstrict-empty-ignore'),
        pytest.param(False, ['rdsadmin'], True, id='non-dbstrict-with-ignore'),
        pytest.param(True, [], False, id='dbstrict-omits-template-filter'),
    ],
)
def test_statement_metrics_v1_filters_template_databases(
    pg_instance, dbstrict, ignore_databases, expect_template_filter
):
    """`PostgresStatementMetrics._load_pg_stat_statements` filters `datistemplate` unless `dbstrict` is set."""
    from datadog_checks.postgres.statements import PG_STAT_STATEMENTS_REQUIRED_COLUMNS, PostgresStatementMetrics

    pg_instance['dbstrict'] = dbstrict
    pg_instance['ignore_databases'] = ignore_databases
    check = PostgreSql('postgres', {}, [pg_instance])
    check.pg_settings = {}
    metrics = PostgresStatementMetrics(check, check._config)

    executed = []
    with (
        mock.patch.object(metrics, '_get_pg_stat_statements_columns', return_value=PG_STAT_STATEMENTS_REQUIRED_COLUMNS),
        mock.patch.object(
            metrics,
            '_execute_query',
            side_effect=lambda query, params=(), **_kwargs: executed.append((query, params)) or ([], None),
        ),
    ):
        metrics._load_pg_stat_statements()

    assert len(executed) == 1
    query, params = executed[0]
    assert 'LEFT JOIN (SELECT oid, rolname FROM pg_roles OFFSET 0) AS pg_roles' in query
    assert ('AND pg_database.datistemplate IS NOT TRUE' in query) is expect_template_filter
    if dbstrict:
        assert 'AND pg_database.datname = %s' in query
        assert params == (check._config.dbname,)
    else:
        assert params == tuple(ignore_databases)


@pytest.mark.unit
@pytest.mark.parametrize(
    'dbstrict, ignore_databases, expect_not_template',
    [
        pytest.param(False, [], True, id='non-dbstrict-empty-ignore'),
        pytest.param(False, ['rdsadmin'], True, id='non-dbstrict-with-ignore'),
        pytest.param(True, [], False, id='dbstrict-skips-template-filter'),
    ],
)
def test_instance_metrics_filters_templates_via_datistemplate(
    pg_instance, dbstrict, ignore_databases, expect_not_template, integration_check
):
    """Instance metrics exclude template databases via `datistemplate` unless `dbstrict` is set."""
    from datadog_checks.postgres.config import build_config
    from datadog_checks.postgres.metrics_cache import PostgresMetricsCache
    from datadog_checks.postgres.version_utils import V10

    pg_instance['dbstrict'] = dbstrict
    pg_instance['ignore_databases'] = ignore_databases
    check = integration_check(pg_instance)
    config, _ = build_config(check=check)
    cache = PostgresMetricsCache(config)

    query = cache.get_instance_metrics(V10)['query']
    assert ('AND NOT pd.datistemplate' in query) is expect_not_template
    if dbstrict:
        assert f"AND psd.datname in('{config.dbname}')" in query
    for db in ignore_databases:
        assert f"psd.datname not ilike '{db}'" in query


@pytest.mark.unit
@pytest.mark.parametrize(
    'dbstrict, ignore_databases, expect_template_filter',
    [
        pytest.param(False, [], True, id='non-dbstrict-empty-ignore'),
        pytest.param(False, ['rdsadmin'], True, id='non-dbstrict-with-ignore'),
        pytest.param(True, [], False, id='dbstrict-omits-template-filter'),
    ],
)
def test_statement_samples_filters_template_databases(pg_instance, dbstrict, ignore_databases, expect_template_filter):
    """Statement samples and active connections filter template databases via `datistemplate` unless `dbstrict`."""
    from datadog_checks.postgres.statement_samples import PostgresStatementSamples

    pg_instance['dbstrict'] = dbstrict
    pg_instance['ignore_databases'] = ignore_databases
    check = PostgreSql('postgres', {}, [pg_instance])
    samples = PostgresStatementSamples(check, check._config)

    filters, params = samples._get_extra_filters_and_params()
    assert (
        'AND (datid IS NULL OR datid != ALL(ARRAY(SELECT oid FROM pg_catalog.pg_database WHERE datistemplate)))'
        in filters
    ) is expect_template_filter
    if dbstrict:
        assert filters == ' AND datname = %s'
        assert params == (check._config.dbname,)
    else:
        assert params == tuple(ignore_databases)


@pytest.mark.unit
@pytest.mark.parametrize(
    'activity_cols, expected_predicate',
    [
        pytest.param(
            ['datid', 'datname', 'pid'],
            'AND (datid IS NULL OR datid != ALL(ARRAY(SELECT oid FROM pg_catalog.pg_database WHERE datistemplate)))',
            id='with-datid',
        ),
        pytest.param(
            ['datname', 'pid'],
            'AND (datname IS NULL OR datname != ALL(ARRAY(SELECT datname FROM pg_catalog.pg_database'
            ' WHERE datistemplate)))',
            id='without-datid-falls-back-to-datname',
        ),
    ],
)
def test_statement_samples_template_filter_respects_available_columns(pg_instance, activity_cols, expected_predicate):
    """Custom `pg_stat_activity_view` views lacking `datid` fall back to filtering by `datname`."""
    from datadog_checks.postgres.statement_samples import PostgresStatementSamples

    pg_instance['dbstrict'] = False
    pg_instance['ignore_databases'] = []
    check = PostgreSql('postgres', {}, [pg_instance])
    samples = PostgresStatementSamples(check, check._config)
    samples._pg_stat_activity_cols = activity_cols

    filters, _ = samples._get_extra_filters_and_params()
    assert expected_predicate in filters
    if 'datid' not in activity_cols:
        assert 'datid' not in filters


@pytest.mark.unit
@pytest.mark.parametrize(
    'row, expected',
    [
        pytest.param(([{'Plan': {'Node Type': 'Result'}}],), {'Plan': {'Node Type': 'Result'}}, id='valid-json-plan'),
        pytest.param(('[{"Plan": {"Node Type": "Result"}}]',), None, id='out-explain-text-string'),
        pytest.param(('Seq Scan on foo  (cost=0.00..1.00 rows=1 width=4)',), None, id='plain-text-plan'),
        pytest.param((['Seq Scan on foo'],), None, id='json-array-of-strings'),
        pytest.param(([{'NotAPlan': {}}],), None, id='dict-without-plan-key'),
        pytest.param(([],), None, id='empty-list'),
        pytest.param((None,), None, id='null-column'),
        pytest.param(None, None, id='no-row'),
    ],
)
def test_extract_explain_plan(row, expected):
    from datadog_checks.postgres.util import extract_explain_plan

    assert extract_explain_plan(row) == expected


@pytest.mark.unit
def test_get_db_explain_setup_state_rejects_text_return_and_records_warning(pg_instance, integration_check):
    """OUT explain TEXT returns a str; setup validation must reject it with invalid_result and warn."""
    from datadog_checks.postgres.util import DatabaseConfigurationError, DBExplainError

    pg_instance['dbm'] = True
    pg_instance['query_samples'] = {'enabled': True}
    check = integration_check(pg_instance)
    check._resolved_hostname = 'test.host'

    mock_cursor = mock.MagicMock()
    mock_cursor.fetchone.return_value = ('[{"Plan": {"Node Type": "Result"}}]',)

    mock_conn = mock.MagicMock()
    mock_conn.info.encoding.lower.return_value = 'utf-8'
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    conn_cm = mock.MagicMock()
    conn_cm.__enter__.return_value = mock_conn

    with mock.patch.object(check.db_pool, 'get_connection', return_value=conn_cm):
        with mock.patch.object(check, 'histogram'), mock.patch.object(check, 'record_warning') as mock_warn:
            err_code, err = check.statement_samples._get_db_explain_setup_state('testdb')

    assert err_code == DBExplainError.invalid_result
    assert err is None
    mock_warn.assert_called_once()
    assert mock_warn.call_args[0][0] == DatabaseConfigurationError.undefined_explain_function


@pytest.mark.unit
def test_parameterized_explain_rejects_text_return(pg_instance, integration_check):
    """Parameterized explain path must not slice row[0][0][0] when OUT explain TEXT returns a str."""
    from datadog_checks.postgres.util import DBExplainError
    from datadog_checks.postgres.version_utils import V16

    pg_instance['dbm'] = True
    pg_instance['query_samples'] = {'enabled': True}
    check = integration_check(pg_instance)
    check.version = V16

    epq = check.statement_samples._explain_parameterized_queries
    conn_cm = mock.MagicMock()
    conn_cm.__enter__.return_value = mock.MagicMock()

    with (
        mock.patch.object(check.db_pool, 'get_connection', return_value=conn_cm),
        mock.patch.object(epq, '_set_plan_cache_mode'),
        mock.patch.object(epq, '_create_prepared_statement', return_value=None),
        mock.patch.object(
            epq,
            '_explain_prepared_statement',
            return_value=([('[{"Plan": {"Node Type": "Result"}}]',)], None),
        ),
        mock.patch.object(epq, '_deallocate_prepared_statement'),
    ):
        plan, err_code, err_msg = epq.explain_statement('testdb', 'SELECT $1', 'SELECT ?', 'sig123')

    assert plan is None
    assert err_code == DBExplainError.invalid_result
    assert err_msg is None
