# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import copy
from unittest import mock

import pytest

from datadog_checks.sqlserver import SQLServer
from datadog_checks.sqlserver.const import (
    AO_AG_SYNC_METRICS,
    AO_METRICS_PRIMARY,
    AO_METRICS_SECONDARY,
    AO_REPLICA_FAILOVER_METRICS,
    AO_REPLICA_SYNC_METRICS,
    DATABASE_BACKUP_METRICS,
    DATABASE_FILES_METRICS,
    DATABASE_FRAGMENTATION_METRICS,
    DATABASE_INDEX_METRICS,
    DATABASE_MASTER_FILES,
    DATABASE_SERVICE_CHECK_NAME,
    DATABASE_STATS_METRICS,
    DBM_MIGRATED_METRICS,
    INSTANCE_METRICS,
    INSTANCE_METRICS_DATABASE,
    INSTANCE_METRICS_DATABASE_AO,
    INSTANCE_METRICS_DATABASE_SINGLE,
    INSTANCE_METRICS_NEWER_2016,
    OS_SCHEDULER_METRICS,
    SERVICE_CHECK_NAME,
    STATIC_INFO_SERVERNAME,
    TASK_SCHEDULER_METRICS,
    TEMPDB_FILE_SPACE_USAGE_METRICS,
)

from .common import (
    CHECK_NAME,
    EXPECTED_QUERY_EXECUTOR_AO_METRICS_MEMBER_COMMON,
    EXPECTED_QUERY_EXECUTOR_AO_METRICS_PRIMARY,
    EXPECTED_QUERY_EXECUTOR_AO_METRICS_QUORUM_COMMON,
    EXPECTED_QUERY_EXECUTOR_AO_METRICS_REPLICA_COMMON,
    EXPECTED_QUERY_EXECUTOR_AO_METRICS_SECONDARY,
    SERVER_METRICS,
    SQLSERVER_YEAR,
)
from .utils import always_on, is_always_on, not_windows_ci

INCR_FRACTION_METRICS = {'sqlserver.latches.latch_waits'}
AUTODISCOVERY_DBS = ['master', 'msdb', 'datadog_test-1']
INSTANCE_METRIC_NAMES = {
    metric_name
    for metric_name, _, _, _ in (
        INSTANCE_METRICS + INSTANCE_METRICS_NEWER_2016 + DBM_MIGRATED_METRICS + INSTANCE_METRICS_DATABASE
    )
}
EXPECTED_INSTANCE_METRIC_NAMES = {
    metric_name for metric_name, _, _, _ in INSTANCE_METRICS + INSTANCE_METRICS_DATABASE_SINGLE
} - INCR_FRACTION_METRICS


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_server_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags)

    for metric_name in SERVER_METRICS:
        expected_tags = tags
        aggregator.assert_metric(metric_name, tags=expected_tags, hostname=sqlserver_check.resolved_hostname, count=1)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('enabled', [True, False])
@pytest.mark.parametrize('dbm_enabled', [True, False])
def test_legacy_instance_metrics_option(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    enabled,
    dbm_enabled,
):
    instance_docker_metrics['database_autodiscovery'] = False
    instance_docker_metrics['dbm'] = dbm_enabled
    instance_docker_metrics['include_instance_metrics'] = enabled

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    emitted_instance_metrics = set(aggregator.metric_names) & INSTANCE_METRIC_NAMES
    if enabled:
        assert EXPECTED_INSTANCE_METRIC_NAMES <= emitted_instance_metrics
        if not dbm_enabled:
            assert {metric_name for metric_name, _, _, _ in DBM_MIGRATED_METRICS} <= emitted_instance_metrics
    else:
        assert emitted_instance_metrics == set()


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('enabled', [True, False])
def test_database_instance_metrics_option(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    enabled,
):
    instance_docker_metrics['database_autodiscovery'] = False
    instance_docker_metrics['database_metrics'] = {'instance_metrics': {'enabled': enabled}}

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    emitted_instance_metrics = set(aggregator.metric_names) & INSTANCE_METRIC_NAMES
    if enabled:
        assert EXPECTED_INSTANCE_METRIC_NAMES <= emitted_instance_metrics
    else:
        assert emitted_instance_metrics == set()


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    'legacy_enabled, documented_enabled',
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_instance_metrics_options_agree(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    legacy_enabled,
    documented_enabled,
):
    instance_docker_metrics['database_autodiscovery'] = False
    instance_docker_metrics['include_instance_metrics'] = legacy_enabled
    instance_docker_metrics['database_metrics'] = {'instance_metrics': {'enabled': documented_enabled}}

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    emitted_instance_metrics = set(aggregator.metric_names) & INSTANCE_METRIC_NAMES
    if legacy_enabled and documented_enabled:
        assert EXPECTED_INSTANCE_METRIC_NAMES <= emitted_instance_metrics
    else:
        assert emitted_instance_metrics == set()


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_instance_metrics_autodiscovery(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['autodiscovery_include'] = AUTODISCOVERY_DBS
    instance_docker_metrics['include_instance_metrics'] = True

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(
        aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags, True
    )

    for metric_name, _, _, _ in INSTANCE_METRICS:
        # TODO: we should find a better way to test these metrics
        # remove SQL Server incremental sql fraction metrics for now
        if metric_name in INCR_FRACTION_METRICS:
            continue
        aggregator.assert_metric(metric_name, tags=tags, hostname=sqlserver_check.resolved_hostname, count=1)

    for db in AUTODISCOVERY_DBS:
        for metric_name, _, _, _ in INSTANCE_METRICS_DATABASE_SINGLE:
            aggregator.assert_metric(
                metric_name,
                tags=tags + ['database:{}'.format(db)],
                hostname=sqlserver_check.resolved_hostname,
                count=1,
            )
        if db == 'datadog_test-1' and is_always_on():
            for metric_name, _, _, _ in INSTANCE_METRICS_DATABASE_AO:
                aggregator.assert_metric(
                    metric_name,
                    tags=tags + ['database:{}'.format(db)],
                    hostname=sqlserver_check.resolved_hostname,
                    count=1,
                )


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize("database_autodiscovery", [True, False])
def test_check_database_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    database_autodiscovery,
):
    instance_docker_metrics['database_autodiscovery'] = database_autodiscovery
    if database_autodiscovery:
        instance_docker_metrics['autodiscovery_include'] = AUTODISCOVERY_DBS

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(
        aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags, database_autodiscovery
    )

    dbs = AUTODISCOVERY_DBS if database_autodiscovery else ['master']

    for db in dbs:
        db_tags = tags + ['database:{}'.format(db), 'db:{}'.format(db)]
        for metric_name, _, _ in DATABASE_FILES_METRICS:
            for tag in db_tags + ['database_files_state_desc:ONLINE']:
                aggregator.assert_metric_has_tag(
                    metric_name,
                    tag=tag,
                )
            for tag_prefix in ('file_id', 'file_type', 'file_location'):
                aggregator.assert_metric_has_tag_prefix(
                    metric_name,
                    tag_prefix=tag_prefix,
                )

        for metric_name, _, _ in DATABASE_STATS_METRICS:
            for tag in db_tags + ['database_state_desc:ONLINE']:
                aggregator.assert_metric_has_tag(metric_name, tag=tag)
            aggregator.assert_metric_has_tag_prefix(
                metric_name,
                tag_prefix='database_recovery_model_desc',
            )

        for metric_name, _, _ in DATABASE_BACKUP_METRICS:
            aggregator.assert_metric(metric_name, tags=db_tags, hostname=sqlserver_check.resolved_hostname, count=1)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_index_usage_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    bob_conn,
):
    instance_docker_metrics['database'] = 'datadog_test-1'
    instance_docker_metrics['include_index_usage_metrics'] = True
    instance_docker_metrics['ignore_missing_database'] = True

    # Cause an index seek
    bob_conn.execute_with_retries(
        query="SELECT * FROM [datadog_test-1].dbo.ϑings WHERE name = 'foo'",
        database=instance_docker_metrics['database'],
        retries=1,
        return_result=False,
    )
    # Cause an index scan
    bob_conn.execute_with_retries(
        query="SELECT * FROM [datadog_test-1].dbo.ϑings WHERE name LIKE '%foo%'",
        database=instance_docker_metrics['database'],
        retries=1,
        return_result=False,
    )
    # Cause an index lookup
    bob_conn.execute_with_retries(
        query="SELECT id FROM [datadog_test-1].dbo.ϑings WHERE name = 'foo'",
        database=instance_docker_metrics['database'],
        retries=1,
        return_result=False,
    )
    # Cause an index update
    bob_conn.execute_with_retries(
        query="UPDATE [datadog_test-1].dbo.ϑings SET id = 1 WHERE name = 'foo'",
        database=instance_docker_metrics['database'],
        retries=1,
        return_result=False,
    )

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags)

    for metric_name in DATABASE_INDEX_METRICS:
        expected_tags = tags + [
            'db:{}'.format(instance_docker_metrics['database']),
            'index_name:thingsindex',
            'table:ϑings',
            'schema:dbo',
        ]
        aggregator.assert_metric(metric_name, tags=expected_tags, hostname=sqlserver_check.resolved_hostname, count=1)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_task_scheduler_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    instance_docker_metrics['include_task_scheduler_metrics'] = True

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags)

    for metric_name, _, _ in TASK_SCHEDULER_METRICS:
        for tag in tags:
            aggregator.assert_metric_has_tag(metric_name, tag=tag)
        for tag_prefix in ('scheduler_id',):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name, _, _ in OS_SCHEDULER_METRICS:
        for tag_prefix in ('parent_node_id',):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_master_files_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    instance_docker_metrics['include_master_files_metrics'] = True

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags)

    dbs = AUTODISCOVERY_DBS + ['model', 'tempdb']

    for db in dbs:
        for metric_name, _, _ in DATABASE_MASTER_FILES:
            db_tags = tags + ['database:{}'.format(db), 'db:{}'.format(db)]
            for tag in db_tags + ['database_files_state_desc:ONLINE']:
                aggregator.assert_metric_has_tag(
                    metric_name,
                    tag=tag,
                )
            for tag_prefix in ('file_id', 'file_type', 'file_location'):
                aggregator.assert_metric_has_tag_prefix(
                    metric_name,
                    tag_prefix=tag_prefix,
                )


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize("database_autodiscovery", [True, False])
def test_check_db_fragmentation_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    database_autodiscovery,
):
    instance_docker_metrics['include_db_fragmentation_metrics'] = True
    instance_docker_metrics['database_autodiscovery'] = database_autodiscovery
    if database_autodiscovery:
        instance_docker_metrics['autodiscovery_include'] = AUTODISCOVERY_DBS

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(
        aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags, database_autodiscovery
    )

    dbs = AUTODISCOVERY_DBS if database_autodiscovery else ['master']

    for db in dbs:
        db_tags = tags + ['database_name:{}'.format(db), 'db:{}'.format(db)]
        for metric_name, _, _ in DATABASE_FRAGMENTATION_METRICS:
            for tag in db_tags:
                aggregator.assert_metric_has_tag(metric_name, tag=tag)
            for tag_prefix in ('index_id', 'index_name', 'object_name', 'schema'):
                aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_tempdb_file_space_usage_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    instance_docker_metrics['include_tempdb_file_space_usage_metrics'] = True

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags)

    for metric_name, _, _ in TEMPDB_FILE_SPACE_USAGE_METRICS:
        expected_tags = tags + ['database:tempdb', 'database_id:2', 'db:tempdb']
        aggregator.assert_metric(metric_name, tags=expected_tags, hostname=sqlserver_check.resolved_hostname, count=1)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.skipif(SQLSERVER_YEAR < 2016, reason='Metric not supported')
def test_check_incr_fraction_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    bob_conn_raw,
):
    instance_docker_metrics['database'] = 'datadog_test-1'
    instance_docker_metrics['ignore_missing_database'] = True
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    sqlserver_check.run()
    previous_value = copy.deepcopy(sqlserver_check.sqlserver_incr_fraction_metric_previous_values)

    cursor = bob_conn_raw.cursor()

    # Creating a test case to assert changes in the "Average Latch Wait Time (ms)" may be a bit tricky
    # since latches are internal mechanisms used by SQL Server to manage access to its data structures.
    # However, we can try to generate latch contention artificially by creating a hot spot in tempdb and
    # aggressively manipulating temporary tables. But this approach does not guarantee that the latch
    # contention will be high enough to trigger a change in the "Average Latch Wait Time (ms)" metric.
    cursor.execute(
        '''
    BEGIN
        CREATE TABLE #TempContention (
            ID INT IDENTITY PRIMARY KEY,
            SomeData CHAR(8000) -- Large row size to consume more space
        );

        DECLARE @i INT = 0;
        WHILE @i < 10000
        BEGIN
            INSERT INTO #TempContention (SomeData) VALUES (REPLICATE('X',8000));
            SET @i = @i + 1;
        END
        DROP TABLE #TempContention;
    END
    '''
    )
    sqlserver_check.run()
    cursor.close()

    key_tags = sqlserver_check._config.tags
    tags = key_tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    check_sqlserver_can_connect(aggregator, instance_docker_metrics['host'], sqlserver_check.resolved_hostname, tags)

    for metric_name in INCR_FRACTION_METRICS:
        key = "{}:{}".format(metric_name, "".join(key_tags))
        if (
            key in previous_value
            and key in sqlserver_check.sqlserver_incr_fraction_metric_previous_values
            and previous_value[key] == sqlserver_check.sqlserver_incr_fraction_metric_previous_values[key]
        ):
            continue
        aggregator.assert_metric(metric_name, tags=tags, hostname=sqlserver_check.resolved_hostname)

    sqlserver_check.cancel()


@not_windows_ci
@always_on
@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_ao_primary_replica(aggregator, dd_run_check, init_config, instance_ao_docker_primary):
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_ao_docker_primary])
    dd_run_check(sqlserver_check)

    for metric_name, _, _ in AO_METRICS_PRIMARY:
        for tag_prefix in ('availability_group', 'availability_group_name', 'synchronization_health_desc'):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name, _, _ in AO_AG_SYNC_METRICS:
        for tag_prefix in ('availability_group', 'availability_group_name', 'synchronization_health_desc'):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name, _, _ in AO_REPLICA_SYNC_METRICS:
        for tag_prefix in (
            'availability_group',
            'availability_group_name',
            'synchronization_state_desc',
            'replica_server_name',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name, _, _ in AO_REPLICA_FAILOVER_METRICS:
        for tag_prefix in (
            'availability_group',
            'availability_group_name',
            'failover_mode_desc',
            'is_primary_replica',
            'replica_server_name',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_PRIMARY:
        for tag_prefix in (
            'availability_group',
            'availability_group_name',
            'availability_mode',
            'database_id',
            'database_name',
            'database_state',
            'failover_cluster',
            'failover_mode',
            'replica_id',
            'replica_role',
            'replica_server_name',
            'synchronization_state',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_REPLICA_COMMON:
        for tag_prefix in (
            'availability_group',
            'availability_group_name',
            'availability_mode',
            'database_id',
            'database_name',
            'database_state',
            'failover_cluster',
            'failover_mode',
            'replica_id',
            'replica_role',
            'replica_server_name',
            'synchronization_state',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_QUORUM_COMMON:
        for tag_prefix in (
            'quorum_type',
            'quorum_state',
            'failover_cluster',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_MEMBER_COMMON:
        for tag_prefix in (
            'member_name',
            'member_type',
            'member_state',
            'failover_cluster',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name, _, _ in AO_METRICS_SECONDARY:
        aggregator.assert_metric(metric_name, count=0)


@not_windows_ci
@always_on
@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_ao_metrics_without_wsfc_quorum(aggregator, dd_run_check, init_config, instance_ao_docker_primary):
    """`sys.dm_hadr_cluster` returns no row when the WSFC node has no quorum. Running the real AG query
    with that lookup forced empty must still emit replica metrics, without the `failover_cluster` tag."""
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_ao_docker_primary])
    execute_query_raw = sqlserver_check.execute_query_raw
    cluster_lookup = 'FROM sys.dm_hadr_cluster)'
    rewritten_queries = []

    def execute_without_cluster_row(query, *args, **kwargs):
        if cluster_lookup in query:
            query = query.replace(cluster_lookup, 'FROM sys.dm_hadr_cluster WHERE 1 = 0)')
            rewritten_queries.append(query)
        return execute_query_raw(query, *args, **kwargs)

    with mock.patch.object(sqlserver_check, 'execute_query_raw', side_effect=execute_without_cluster_row):
        dd_run_check(sqlserver_check)

    assert any('sys.availability_groups AS AG' in query for query in rewritten_queries)
    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_REPLICA_COMMON:
        aggregator.assert_metric(metric_name)
        for metric in aggregator.metrics(metric_name):
            assert not any(tag.startswith('failover_cluster:') for tag in metric.tags)


@not_windows_ci
@always_on
@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_check_ao_secondary_replica(aggregator, dd_run_check, init_config, instance_ao_docker_secondary):
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_ao_docker_secondary])
    dd_run_check(sqlserver_check)

    for metric_name, _, _ in AO_METRICS_SECONDARY:
        for tag_prefix in ('availability_group', 'availability_group_name', 'synchronization_health_desc'):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name, _, _ in AO_AG_SYNC_METRICS:
        for tag_prefix in ('availability_group', 'availability_group_name', 'synchronization_health_desc'):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name, _, _ in AO_REPLICA_SYNC_METRICS:
        for tag_prefix in (
            'availability_group',
            'availability_group_name',
            'synchronization_state_desc',
            'synchronization_state',
            'replica_server_name',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_SECONDARY:
        for tag_prefix in (
            'availability_group',
            'availability_group_name',
            'availability_mode',
            'database_id',
            'database_name',
            'database_state',
            'failover_cluster',
            'failover_mode',
            'replica_id',
            'replica_role',
            'replica_server_name',
            'synchronization_state',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_REPLICA_COMMON:
        for tag_prefix in (
            'availability_group',
            'availability_group_name',
            'availability_mode',
            'database_id',
            'database_name',
            'database_state',
            'failover_cluster',
            'failover_mode',
            'replica_id',
            'replica_role',
            'replica_server_name',
            'synchronization_state',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_QUORUM_COMMON:
        for tag_prefix in (
            'quorum_type',
            'quorum_state',
            'failover_cluster',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_MEMBER_COMMON:
        for tag_prefix in (
            'member_name',
            'member_type',
            'member_state',
            'failover_cluster',
        ):
            aggregator.assert_metric_has_tag_prefix(metric_name, tag_prefix=tag_prefix)

    for metric_name, _, _ in AO_METRICS_PRIMARY:
        aggregator.assert_metric(metric_name, count=0)

    for metric_name in EXPECTED_QUERY_EXECUTOR_AO_METRICS_PRIMARY:
        aggregator.assert_metric(metric_name, count=0)


def check_sqlserver_can_connect(aggregator, host, resolved_hostname, tags, autodiscovery=False):
    expected_tags = tags + [
        'connection_host:{}'.format(host),
        'sqlserver_host:{}'.format(resolved_hostname),
        'db:master',
    ]
    aggregator.assert_service_check(SERVICE_CHECK_NAME, status=SQLServer.OK, tags=expected_tags)
    if autodiscovery:
        aggregator.assert_service_check(DATABASE_SERVICE_CHECK_NAME, status=SQLServer.OK, tags=expected_tags)
