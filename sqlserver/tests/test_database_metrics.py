# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


from copy import deepcopy
from decimal import Decimal
from unittest import mock

import pytest

from datadog_checks.sqlserver import SQLServer
from datadog_checks.sqlserver.const import (
    ENGINE_EDITION_AZURE_MANAGED_INSTANCE,
    ENGINE_EDITION_AZURE_SYNAPSE_ANALYTICS,
    ENGINE_EDITION_AZURE_SYNAPSE_SERVERLESS_POOL,
    ENGINE_EDITION_ENTERPRISE,
    ENGINE_EDITION_EXPRESS,
    ENGINE_EDITION_SQL_DATABASE,
    ENGINE_EDITION_STANDARD,
    SQLSERVER_PARAMETER_LIMIT,
    STATIC_INFO_ENGINE_EDITION,
    STATIC_INFO_MAJOR_VERSION,
    STATIC_INFO_SERVERNAME,
    STATIC_INFO_YEAR,
)
from datadog_checks.sqlserver.database_metrics import (
    SqlserverAoMetrics,
    SqlserverAvailabilityGroupsMetrics,
    SqlserverAvailabilityReplicasMetrics,
    SqlserverCpuMetrics,
    SqlserverDatabaseBackupMetrics,
    SqlserverDatabaseFilesMetrics,
    SqlserverDatabaseReplicationStatsMetrics,
    SqlserverDatabaseStatsMetrics,
    SqlserverDBFragmentationMetrics,
    SqlserverFciMetrics,
    SqlserverFileStatsMetrics,
    SqlserverIndexUsageMetrics,
    SqlserverMasterFilesMetrics,
    SqlserverOsSchedulersMetrics,
    SqlserverOsTasksMetrics,
    SqlserverPrimaryLogShippingMetrics,
    SqlserverSecondaryLogShippingMetrics,
    SqlserverServerStateMetrics,
    SqlserverTableSizeMetrics,
    SqlserverTempDBFileSpaceUsageMetrics,
)
from datadog_checks.sqlserver.sqlserver import KEY_PREFIX
from datadog_checks.sqlserver.utils import Database

from .common import (
    CHECK_NAME,
    CPU_METRICS,
    SQLSERVER_ENGINE_EDITION,
    SQLSERVER_MAJOR_VERSION,
    SQLSERVER_YEAR,
)

INCR_FRACTION_METRICS = {'sqlserver.latches.latch_wait_time'}
AUTODISCOVERY_DBS = ['master', 'msdb', 'datadog_test-1']

STATIC_SERVER_INFO = {
    STATIC_INFO_YEAR: SQLSERVER_YEAR,
    STATIC_INFO_ENGINE_EDITION: SQLSERVER_ENGINE_EDITION,
    STATIC_INFO_MAJOR_VERSION: SQLSERVER_MAJOR_VERSION,
}

AUTODISCOVERY_FILTERED_INSTANCE_METRICS = [
    'sqlserver.files.size_on_disk',
    'sqlserver.database.user_access',
    'sqlserver.database.backup_count',
]


@pytest.mark.unit
@pytest.mark.parametrize(
    'database_metric_class',
    [SqlserverFileStatsMetrics, SqlserverDatabaseStatsMetrics, SqlserverDatabaseBackupMetrics],
)
def test_instance_level_database_metrics_stay_within_parameter_limit(
    init_config,
    instance_docker_metrics,
    database_metric_class,
):
    databases = [f'database_{index}' for index in range(SQLSERVER_PARAMETER_LIMIT + 1)]
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    database_metrics = database_metric_class(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=sqlserver_check.execute_query_raw,
        databases=databases,
    )

    query_params = [query.get('params', ()) for query in database_metrics.queries]

    assert all(len(params) <= SQLSERVER_PARAMETER_LIMIT for params in query_params)
    assert [database for params in query_params for database in params] == databases


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    'database_metric_class, metric_name',
    [
        (SqlserverFileStatsMetrics, 'sqlserver.files.size_on_disk'),
        (SqlserverDatabaseStatsMetrics, 'sqlserver.database.state'),
        (SqlserverDatabaseBackupMetrics, 'sqlserver.database.backup_count'),
    ],
)
def test_instance_level_database_metrics_collect_all_batches(
    aggregator,
    init_config,
    instance_docker_metrics,
    database_metric_class: type,
    metric_name: str,
):
    """SDBM-3131: full batches must execute through the configured SQL Server driver."""
    # Isolate the parameter limit from the cost of DB_NAME permission checks on large synthetic filters.
    instance_docker_metrics.update(username='sa', password='Password123')
    databases = [f'sdbm_3131_missing_{index}' for index in range(2 * SQLSERVER_PARAMETER_LIMIT + 1)]
    expected_databases = ['master', 'msdb', 'tempdb']
    for index, database in enumerate(expected_databases):
        databases[index * SQLSERVER_PARAMETER_LIMIT] = database

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    database_metrics = database_metric_class(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=sqlserver_check.execute_query_raw,
        databases=databases,
    )

    with sqlserver_check.connection.open_managed_default_connection(KEY_PREFIX):
        database_metrics.execute()

    for database in expected_databases:
        aggregator.assert_metric_has_tag(metric_name, f'db:{database}')


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('metric_name', AUTODISCOVERY_FILTERED_INSTANCE_METRICS)
def test_instance_level_database_metrics_respect_autodiscovery(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    metric_name,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['autodiscovery_include'] = ['master']

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    aggregator.assert_metric_has_tag(metric_name, 'db:master')
    aggregator.assert_metric_has_tag(metric_name, 'db:msdb', count=0)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_instance_level_database_metrics_remain_unfiltered_without_autodiscovery(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    dd_run_check(sqlserver_check)

    for metric_name in AUTODISCOVERY_FILTERED_INSTANCE_METRICS:
        aggregator.assert_metric_has_tag(metric_name, 'db:master')
        aggregator.assert_metric_has_tag(metric_name, 'db:msdb')


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_file_stats_metrics', [True, False])
def test_sqlserver_file_stats_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_file_stats_metrics,
):
    print("STATIC_SERVER_INFO", STATIC_SERVER_INFO)
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'file_stats_metrics': {'enabled': include_file_stats_metrics},
    }

    mocked_results = [
        ('master', 'ONLINE', 'master', '/xx/master.mdf', 89, 0, 0, 73, 16, 3153920, 933888, 59, 98, 4194304),
        ('master', 'ONLINE', 'mastlog', '/xx/mastlog.ldf', 22, 0, 0, 3, 19, 750592, 580608, 11, 97, 786432),
        ('tempdb', 'ONLINE', 'tempdev', '/xx/tempdb.mdf', 3, 0, 0, 3, 0, 1728512, 32768, 29, 4, 8388608),
        ('tempdb', 'ONLINE', 'templog', '/xx/templog.ldf', 1, 0, 0, 1, 0, 1007616, 16384, 7, 3, 8388608),
        ('model', 'ONLINE', 'modeldev', '/xx/model.mdf', 22, 0, 0, 17, 5, 35151872, 409600, 59, 44, 8388608),
        ('model', 'ONLINE', 'modellog', '/xx/modellog.ldf', 19, 0, 0, 12, 7, 1162752, 317440, 14, 48, 8388608),
        ('msdb', 'ONLINE', 'MSDBData', '/xx/MSDBData.mdf', 34, 0, 0, 29, 5, 3891200, 196608, 62, 23, 14024704),
        ('msdb', 'ONLINE', 'MSDBLog', '/xx/MSDBLog.ldf', 12, 0, 0, 3, 9, 1338368, 180736, 10, 30, 524288),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    file_stats_metrics = SqlserverFileStatsMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [file_stats_metrics]

    dd_run_check(sqlserver_check)

    if not include_file_stats_metrics:
        assert file_stats_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            db, state, logical_name, file_location, *metric_values = result
            metrics = zip(file_stats_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'db:{db}',
                f'state:{state}',
                f'logical_name:{logical_name}',
                f'file_location:{file_location}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_ao_metrics', [True, False])
def test_sqlserver_ao_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_ao_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'ao_metrics': {'enabled': include_ao_metrics},
    }

    # Mocked results
    mocked_ao_availability_groups = [
        (
            'primary',  # replica_role
            'master',  # database_name
            '0769C993-7AD1-4BA0-B319-5C8580B9A686',  # availability_group
            'RDSAG0',  # availability_group_name
            'EC2AMAZ-J78JTN1',  # replica_server_name
            '5',  # database_id
            '119CFD6A-C903-4E9E-B44A-D29CDB6633AA',  # replica_id
            'rds_cluster',  # failover_cluster
            'synchronous_commit',  # availability_mode
            'automatic',  # failover_mode
            None,  # database_state
            'synchronized',  # synchronization_state
            1,  # filestream_send_rate
            5,  # log_send_queue_size
            1,  # log_send_rate
            50,  # redo_queue_size
            23,  # redo_rate
            1,  # replica_status
            1,  # is_primary_replica
            300,  # low_water_mark_for_ghosts
            1,  # secondary_lag_seconds
        ),
    ]
    mocked_ao_failover_cluster = [('node_majority', 'normal_quorum', '', 1, 1)]
    mocked_ao_failover_cluster_member = [('08cd6223c153', 'cluster_node', 'up', '', 1, 1, 1)]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    execute_query_handler_mocked = mock.MagicMock()
    execute_query_handler_mocked.side_effect = [
        mocked_ao_availability_groups,
        mocked_ao_failover_cluster,
        mocked_ao_failover_cluster_member,
    ]

    ao_metrics = SqlserverAoMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [ao_metrics]

    dd_run_check(sqlserver_check)

    if not include_ao_metrics:
        assert ao_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_ao_availability_groups:
            (
                replica_role,
                database_name,
                availability_group,
                availability_group_name,
                replica_server_name,
                database_id,
                replica_id,
                failover_cluster,
                availability_mode,
                failover_mode,
                database_state,
                synchronization_state,
                *metric_values,
            ) = result
            metrics = zip(
                ao_metrics.metric_names()[0],
                [
                    *metric_values,
                ],
            )
            expected_tags = [
                f'replica_role:{replica_role}',
                f'database_name:{database_name}',
                f'availability_group:{availability_group}',
                f'availability_group_name:{availability_group_name}',
                f'replica_server_name:{replica_server_name}',
                f'database_id:{database_id}',
                f'replica_id:{replica_id}',
                f'failover_cluster:{failover_cluster}',
                f'availability_mode:{availability_mode}',
                f'failover_mode:{failover_mode}',
                f'database_state:{database_state}',
                f'synchronization_state:{synchronization_state}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)
        for result in mocked_ao_failover_cluster:
            quorum_type, quorum_state, failover_cluster, *metric_values = result
            metrics = zip(ao_metrics.metric_names()[1], metric_values)
            expected_tags = [
                f'quorum_type:{quorum_type}',
                f'quorum_state:{quorum_state}',
                f'failover_cluster:{failover_cluster}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)
        for result in mocked_ao_failover_cluster_member:
            member_name, member_type, member_state, failover_cluster, *metric_values = result
            metrics = zip(ao_metrics.metric_names()[2], metric_values)
            expected_tags = [
                f'member_name:{member_name}',
                f'member_type:{member_type}',
                f'member_state:{member_state}',
                f'failover_cluster:{failover_cluster}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


def test_sqlserver_availability_groups_query_uses_parameterized_queries(init_config, instance_docker_metrics):
    ag_with_quotes = "AG1'; DROP TABLE foo; --"
    instance_docker_metrics['database_metrics'] = {
        'ao_metrics': {'enabled': True, 'availability_group': ag_with_quotes},
    }
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    metrics = SqlserverAvailabilityGroupsMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=mock.MagicMock(),
    )
    q = metrics.queries[0]
    assert "resource_group_id = ?" in q['query']
    assert q['params'] == (ag_with_quotes,)


def test_sqlserver_database_replication_stats_query_uses_parameterized_queries(init_config, instance_docker_metrics):
    ag_with_quotes = "AG1'; DROP TABLE foo; --"
    instance_docker_metrics['database_metrics'] = {
        'ao_metrics': {'enabled': True, 'availability_group': ag_with_quotes},
    }
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    metrics = SqlserverDatabaseReplicationStatsMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=mock.MagicMock(),
    )
    q = metrics.queries[0]
    assert "resource_group_id = ?" in q['query']
    assert q['params'] == (ag_with_quotes,)


def test_sqlserver_availability_replicas_query_uses_parameterized_queries(init_config, instance_docker_metrics):
    ag_with_quotes = "AG1'; DROP TABLE foo; --"
    db_with_quotes = "mydb'; DROP TABLE bar; --"
    instance_docker_metrics['database_metrics'] = {
        'ao_metrics': {'enabled': True, 'availability_group': ag_with_quotes, 'ao_database': db_with_quotes},
    }
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    metrics = SqlserverAvailabilityReplicasMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=mock.MagicMock(),
    )
    q = metrics.queries[0]
    assert "resource_group_id = ?" in q['query']
    assert "database_name = ?" in q['query']
    assert q['params'] == (ag_with_quotes, db_with_quotes)


@pytest.mark.parametrize(
    'engine_edition, major_version, expected',
    [
        (ENGINE_EDITION_AZURE_MANAGED_INSTANCE, 12, True),
        (ENGINE_EDITION_SQL_DATABASE, 12, False),
        (SQLSERVER_ENGINE_EDITION, 12, False),
        (SQLSERVER_ENGINE_EDITION, 13, True),
    ],
)
def test_sqlserver_ao_metrics_secondary_lag_support(
    init_config, instance_docker_metrics, engine_edition, major_version, expected
):
    instance_docker_metrics['database_metrics'] = {
        'ao_metrics': {'enabled': True},
    }
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    ao_metrics = SqlserverAoMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info={
            STATIC_INFO_ENGINE_EDITION: engine_edition,
            STATIC_INFO_MAJOR_VERSION: major_version,
        },
        execute_query_handler=mock.MagicMock(),
    )

    assert ("DRS.secondary_lag_seconds" in ao_metrics.queries[0]['query']) is expected
    assert ("sqlserver.ao.secondary_lag_seconds" in ao_metrics.metric_names()[0]) is expected


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_ao_metrics', [True, False])
@pytest.mark.parametrize(
    'availability_group,mocked_results',
    [
        pytest.param(
            None,
            [('AG1', 'AG1', 'HEALTHY', 2, 1, None), ('AG2', 'AG2', 'HEALTHY', 2, 1, None)],
            id='no availability_group',
        ),
        pytest.param('AG1', [('AG1', 'AG1', 'HEALTHY', 2, 1, None)], id='availability_group set'),
    ],
)
def test_sqlserver_availability_groups_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_ao_metrics,
    availability_group,
    mocked_results,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'ao_metrics': {'enabled': include_ao_metrics},
    }
    if availability_group:
        instance_docker_metrics['database_metrics']['ao_metrics']['availability_group'] = availability_group

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None, params=None):
        return mocked_results

    availability_groups_metrics = SqlserverAvailabilityGroupsMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    if availability_group:
        q = availability_groups_metrics.queries[0]
        assert "resource_group_id = ?" in q['query']
        assert q.get('params') == (availability_group,)

    sqlserver_check._database_metrics = [availability_groups_metrics]

    dd_run_check(sqlserver_check)

    if not include_ao_metrics:
        assert availability_groups_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            ag, availability_group_name, synchronization_health_desc, *metric_values = result
            metrics = zip(availability_groups_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'availability_group:{ag}',
                f'availability_group_name:{availability_group_name}',
                f'synchronization_health_desc:{synchronization_health_desc}',
            ] + tags
            for metric_name, metric_value in metrics:
                if metric_value is not None:
                    aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)
            if availability_group:
                assert ag == availability_group


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_ao_metrics', [True, False])
@pytest.mark.parametrize(
    'availability_group,only_emit_local,mocked_results',
    [
        pytest.param(
            None,
            None,
            [
                ('AG1', 'AG1', 'aoag_secondary', 'HEALTHY', 2),
                ('AG1', 'AG1', 'aoag_primary', 'HEALTHY', 2),
            ],
            id='no availability_group, no only_emit_local',
        ),
        pytest.param(
            'AG1',
            None,
            [
                ('AG1', 'AG1', 'aoag_secondary', 'HEALTHY', 2),
                ('AG1', 'AG1', 'aoag_primary', 'HEALTHY', 2),
            ],
            id='availability_group set, no only_emit_local',
        ),
        pytest.param(
            None,
            True,
            [('AG1', 'AG1', 'aoag_primary', 'HEALTHY', 2)],
            id='no availability_group, only_emit_local is True',
        ),
        pytest.param(
            'AG1',
            True,
            [('AG1', 'AG1', 'aoag_primary', 'HEALTHY', 2)],
            id='availability_group set, only_emit_local is True',
        ),
    ],
)
def test_sqlserver_database_replication_stats_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_ao_metrics,
    availability_group,
    only_emit_local,
    mocked_results,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'ao_metrics': {'enabled': include_ao_metrics},
    }
    if availability_group:
        instance_docker_metrics['database_metrics']['ao_metrics']['availability_group'] = availability_group
    if only_emit_local:
        instance_docker_metrics['database_metrics']['ao_metrics']['only_emit_local'] = only_emit_local

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None, params=None):
        return mocked_results

    database_replication_stats_metrics = SqlserverDatabaseReplicationStatsMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    if availability_group:
        assert "resource_group_id = ?" in database_replication_stats_metrics.queries[0]['query']
        assert availability_group in database_replication_stats_metrics.queries[0].get('params', ())
    if only_emit_local:
        assert "is_local = 1" in database_replication_stats_metrics.queries[0]['query']

    sqlserver_check._database_metrics = [database_replication_stats_metrics]

    dd_run_check(sqlserver_check)

    if not include_ao_metrics:
        assert database_replication_stats_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            ag, availability_group_name, replica_server_name, synchronization_state_desc, *metric_values = result
            metrics = zip(database_replication_stats_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'availability_group:{ag}',
                f'availability_group_name:{availability_group_name}',
                f'replica_server_name:{replica_server_name}',
                f'synchronization_state_desc:{synchronization_state_desc}',
            ] + tags
            for metric_name, metric_value in metrics:
                if metric_value is not None:
                    aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)
            if availability_group:
                assert ag == availability_group


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_ao_metrics', [True, False])
@pytest.mark.parametrize(
    'availability_group,only_emit_local,ao_database,mocked_results',
    [
        pytest.param(
            None,
            None,
            None,
            [
                ('datadog_test', 'AG1', 'AG1', 'aoag_primary', 'MANUAL', True, 1, True),
                ('datadog_test', 'AG1', 'AG1', 'aoag_secondary', 'MANUAL', False, 1, True),
            ],
            id='no availability_group, no only_emit_local, no ao_database',
        ),
        pytest.param(
            'AG1',
            None,
            None,
            [
                ('datadog_test', 'AG1', 'AG1', 'aoag_primary', 'MANUAL', True, 1, True),
                ('datadog_test', 'AG1', 'AG1', 'aoag_secondary', 'MANUAL', False, 1, True),
            ],
            id='availability_group set, no only_emit_local, no ao_database',
        ),
        pytest.param(
            None,
            True,
            None,
            [('datadog_test', 'AG1', 'AG1', 'aoag_primary', 'MANUAL', True, 1, True)],
            id='no availability_group, only_emit_local is True, no ao_database',
        ),
        pytest.param(
            'AG1',
            True,
            None,
            [('datadog_test', 'AG1', 'AG1', 'aoag_primary', 'MANUAL', True, 1, True)],
            id='availability_group set, only_emit_local is True, no ao_database',
        ),
        pytest.param(
            None,
            None,
            'my_db',
            [],
            id='no availability_group, no only_emit_local, ao_database set',
        ),
        pytest.param(
            'AG1',
            None,
            'datadog_test',
            [
                ('datadog_test', 'AG1', 'AG1', 'aoag_primary', 'MANUAL', True, 1, True),
                ('datadog_test', 'AG1', 'AG1', 'aoag_secondary', 'MANUAL', False, 1, True),
            ],
            id='availability_group set, no only_emit_local, ao_database set',
        ),
        pytest.param(
            None,
            True,
            'datadog_test',
            [('datadog_test', 'AG1', 'AG1', 'aoag_primary', 'MANUAL', True, 1, True)],
            id='no availability_group, only_emit_local is True, ao_database set',
        ),
        pytest.param(
            'AG1',
            True,
            'datadog_test',
            [('datadog_test', 'AG1', 'AG1', 'aoag_primary', 'MANUAL', True, 1, True)],
            id='availability_group set, only_emit_local is True, ao_database set',
        ),
    ],
)
def test_sqlserver_availability_replicas_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_ao_metrics,
    availability_group,
    only_emit_local,
    ao_database,
    mocked_results,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'ao_metrics': {'enabled': include_ao_metrics},
    }
    if availability_group:
        instance_docker_metrics['database_metrics']['ao_metrics']['availability_group'] = availability_group
    if only_emit_local:
        instance_docker_metrics['database_metrics']['ao_metrics']['only_emit_local'] = only_emit_local
    if ao_database:
        instance_docker_metrics['database_metrics']['ao_metrics']['ao_database'] = ao_database

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None, params=None):
        return mocked_results

    availability_replicas_metrics = SqlserverAvailabilityReplicasMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    if availability_group:
        assert "resource_group_id = ?" in availability_replicas_metrics.queries[0]['query']
        assert availability_group in availability_replicas_metrics.queries[0].get('params', ())
    if only_emit_local:
        assert "is_local = 1" in availability_replicas_metrics.queries[0]['query']
    if ao_database:
        assert "database_name = ?" in availability_replicas_metrics.queries[0]['query']
        assert ao_database in availability_replicas_metrics.queries[0].get('params', ())

    sqlserver_check._database_metrics = [availability_replicas_metrics]

    dd_run_check(sqlserver_check)

    if not include_ao_metrics:
        assert availability_replicas_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            (
                database_name,
                ag,
                availability_group_name,
                replica_server_name,
                failover_mode_desc,
                is_primary_replica,
                *metric_values,
            ) = result
            metrics = zip(availability_replicas_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'db:{database_name}',
                f'availability_group:{ag}',
                f'availability_group_name:{availability_group_name}',
                f'replica_server_name:{replica_server_name}',
                f'failover_mode_desc:{failover_mode_desc}',
                f'is_primary_replica:{is_primary_replica}',
            ] + tags
            for metric_name, metric_value in metrics:
                if metric_value is not None:
                    aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)
            if availability_group:
                assert ag == availability_group


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_fci_metrics', [True, False])
def test_sqlserver_fci_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_fci_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'fci_metrics': {'enabled': include_fci_metrics},
    }

    mocked_results = [
        ('node1', 'up', 'cluster1', 0, 1),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    fci_metrics = SqlserverFciMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [fci_metrics]

    dd_run_check(sqlserver_check)

    if not include_fci_metrics:
        assert fci_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            node_name, status, failover_cluster, *metric_values = result
            metrics = zip(fci_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'node_name:{node_name}',
                f'status:{status}',
                f'failover_cluster:{failover_cluster}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_sqlserver_fci_metrics_without_cluster_name(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    """When sys.dm_hadr_cluster has no rows (HADR not configured), the OUTER APPLY returns NULL
    for cluster_name. FCI metrics should still be collected, and the failover_cluster tag should
    be omitted thanks to the tag_not_null column type."""
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'fci_metrics': {'enabled': True},
    }

    # Columns: (node_name, status_description, cluster_name, status, is_current_owner)
    mocked_results = [
        ('node1', 'up', None, 0, 1),
        ('node2', 'down', None, 1, 0),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    fci_metrics = SqlserverFciMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [fci_metrics]

    dd_run_check(sqlserver_check)

    base_tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]

    metric_names = fci_metrics.metric_names()[0]

    for node_name, status, _cluster_name, *metric_values in mocked_results:
        # Metrics should still be emitted with node_name and status tags, but without failover_cluster
        expected_tags = [
            f'node_name:{node_name}',
            f'status:{status}',
        ] + base_tags

        for metric_name, metric_value in zip(metric_names, metric_values):
            aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)

        # Verify that no failover_cluster tag was emitted (tag_not_null skips NULL values)
        for metric_name in metric_names:
            for metric_stub in aggregator.metrics(metric_name):
                if f'node_name:{node_name}' in metric_stub.tags:
                    assert all(not tag.startswith('failover_cluster:') for tag in metric_stub.tags), (
                        "failover_cluster tag should not be present when cluster_name is NULL"
                    )


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_primary_log_shipping_metrics', [True, False])
def test_sqlserver_primary_log_shipping_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_primary_log_shipping_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'primary_log_shipping_metrics': {'enabled': include_primary_log_shipping_metrics},
    }
    mocked_results = [('97E29D89-2FA0-44FF-9EF7-65DA75FE0E3E', 'EC2AMAZ-Q0NCNV5', 'MyDummyDB', 500, 3600)]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    primary_log_shipping_metrics = SqlserverPrimaryLogShippingMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [primary_log_shipping_metrics]

    dd_run_check(sqlserver_check)

    if not include_primary_log_shipping_metrics:
        assert primary_log_shipping_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            primary_id, primary_server, primary_db, *metric_values = result
            metrics = zip(primary_log_shipping_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'primary_id:{primary_id}',
                f'primary_server:{primary_server}',
                f'primary_db:{primary_db}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_secondary_log_shipping_metrics', [True, False])
def test_sqlserver_secondary_log_shipping_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_secondary_log_shipping_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'secondary_log_shipping_metrics': {'enabled': include_secondary_log_shipping_metrics},
    }
    mocked_results = [
        (
            r'EC2AMAZ-Q0NCNV5\MYSECONDARY',
            'MyDummyDB',
            '13269A43-4D79-4473-A8BE-300F0709FF49',
            'EC2AMAZ-Q0NCNV5',
            'MyDummyDB',
            800,
            13000000,
            125000,
            2700,
        )
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    primary_log_shipping_metrics = SqlserverSecondaryLogShippingMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [primary_log_shipping_metrics]

    dd_run_check(sqlserver_check)

    if not include_secondary_log_shipping_metrics:
        assert primary_log_shipping_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            secondary_server, secondary_db, secondary_id, primary_server, primary_db, *metric_values = result
            metrics = zip(primary_log_shipping_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'secondary_server:{secondary_server}',
                f'secondary_db:{secondary_db}',
                f'secondary_id:{secondary_id}',
                f'primary_server:{primary_server}',
                f'primary_db:{primary_db}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_server_state_metrics', [True, False])
def test_sqlserver_server_state_metrics(
    aggregator, dd_run_check, init_config, instance_docker_metrics, include_server_state_metrics
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'server_state_metrics': {'enabled': include_server_state_metrics},
    }

    mocked_results = [(1000, 4, 8589934592, 17179869184, 4294967296, 8589934592)]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    server_state_metrics = SqlserverServerStateMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [server_state_metrics]

    dd_run_check(sqlserver_check)

    if not include_server_state_metrics:
        assert server_state_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            metrics = zip(server_state_metrics.metric_names()[0], result)
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_tempdb_file_space_usage_metrics', [True, False])
def test_sqlserver_tempdb_file_space_usage_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_tempdb_file_space_usage_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'tempdb_file_space_usage_metrics': {'enabled': include_tempdb_file_space_usage_metrics}
    }
    mocked_results = [
        [(2, Decimal('5.375000'), Decimal('0.000000'), Decimal('0.000000'), Decimal('1.312500'), Decimal('1.312500'))]
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    tempdb_file_space_usage_metrics = SqlserverTempDBFileSpaceUsageMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [tempdb_file_space_usage_metrics]

    dd_run_check(sqlserver_check)

    if not include_tempdb_file_space_usage_metrics:
        assert tempdb_file_space_usage_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            database_id, *metric_values = result
            metrics = zip(tempdb_file_space_usage_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'database_id:{database_id}',
                'db:tempdb',
                'database:tempdb',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_index_usage_metrics', [True, False])
@pytest.mark.parametrize('include_index_usage_metrics_tempdb', [True, False])
@pytest.mark.parametrize('index_usage_stats_interval', [None, 600])
def test_sqlserver_index_usage_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_index_usage_metrics,
    include_index_usage_metrics_tempdb,
    index_usage_stats_interval,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'index_usage_metrics': {
            'enabled': include_index_usage_metrics,
            'enabled_tempdb': include_index_usage_metrics_tempdb,
        },
    }
    if index_usage_stats_interval:
        instance_docker_metrics['database_metrics']['index_usage_metrics']['collection_interval'] = (
            index_usage_stats_interval
        )

    mocked_results_non_tempdb = [
        [
            ('master', 'PK__patch_ac__09EA1DC2BD2BC49C', 'dbo', 'patch_action_execution_state', 36, 0, 0, 0),
            ('master', 'PK__rds_comp__2E7CCD4A9E2910C9', 'dbo', 'rds_component_version', 0, 5, 0, 0),
        ],
        [
            ('msdb', 'PK__backupse__21F79AAB9439648C', 'dbo', 'backupset', 0, 1, 0, 0),
        ],
        [
            ('datadog_test-1', 'idx_something', 'dbo', 'some_table', 10, 60, 12, 18),
            ('datadog_test-1', 'idx_something_else', 'dbo', 'some_table', 20, 30, 40, 50),
        ],
    ]
    mocked_results_tempdb = [
        ('tempdb', 'PK__dmv_view__B5A34EE25D72CBFE', 'dbo', 'dmv_view_run_history', 1500, 0, 0, 49),
    ]
    mocked_results = mocked_results_non_tempdb
    if include_index_usage_metrics_tempdb:
        mocked_results += [mocked_results_tempdb]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    execute_query_handler_mocked = mock.MagicMock()
    execute_query_handler_mocked.side_effect = mocked_results

    index_usage_metrics = SqlserverIndexUsageMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
        databases=AUTODISCOVERY_DBS + ['tempdb'],
    )

    expected_collection_interval = index_usage_stats_interval or index_usage_metrics.collection_interval
    assert index_usage_metrics.queries[0]['collection_interval'] == expected_collection_interval

    sqlserver_check._database_metrics = [index_usage_metrics]

    dd_run_check(sqlserver_check)

    if not include_index_usage_metrics:
        assert index_usage_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            for row in result:
                db, index_name, schema, table, *metric_values = row
                metrics = zip(index_usage_metrics.metric_names()[0], metric_values)
                expected_tags = [
                    f'db:{db}',
                    f'index_name:{index_name}',
                    f'schema:{schema}',
                    f'table:{table}',
                ] + tags
                for metric_name, metric_value in metrics:
                    aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)
                if not include_index_usage_metrics_tempdb:
                    assert db != 'tempdb'

    # index_usage_metrics should not be collected because the collection interval is not reached
    aggregator.reset()
    dd_run_check(sqlserver_check)
    for metric_name in index_usage_metrics.metric_names()[0]:
        aggregator.assert_metric(metric_name, count=0)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    'table_names, expected_tables',
    [
        pytest.param([], {'some_table', 'other_table'}, id='unbounded'),
        pytest.param(['some_table'], {'some_table'}, id='bounded'),
    ],
)
def test_sqlserver_index_usage_metrics_table_names(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    table_names,
    expected_tables,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'index_usage_metrics': {'enabled': True, 'enabled_tempdb': False},
    }
    instance_docker_metrics['index_usage_table_names'] = table_names
    mocked_results = [
        ('master', 'some_index', 'dbo', 'some_table', 10, 20, 30, 40),
        ('master', 'other_index', 'dbo', 'other_table', 50, 60, 70, 80),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None, params=None):
        assert "OBJECT_NAME(" not in query
        if table_names:
            assert "WHERE o.name IN (?)" in query
            assert params == tuple(table_names)
            return [row for row in mocked_results if row[3] in params]
        assert "WHERE o.name IN" not in query
        assert params is None
        return mocked_results

    index_usage_metrics = SqlserverIndexUsageMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
        databases=['master'],
    )
    sqlserver_check._database_metrics = [index_usage_metrics]

    dd_run_check(sqlserver_check)

    for metric_name in index_usage_metrics.metric_names()[0]:
        emitted_tables = {
            tag.split(':', 1)[1]
            for metric in aggregator.metrics(metric_name)
            for tag in metric.tags
            if tag.startswith('table:')
        }
        assert emitted_tables == expected_tables


def test_sqlserver_db_fragmentation_query_uses_parameterized_queries(init_config, instance_docker_metrics):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'db_fragmentation_metrics': {'enabled': True, 'enabled_tempdb': False},
    }
    db_with_quotes = "legit_db'; DROP TABLE foo; --"

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    captured_queries = []

    def capture_new_query_executor(queries, **kwargs):
        captured_queries.extend(queries)
        return mock.MagicMock()

    db_fragmentation_metrics = SqlserverDBFragmentationMetrics(
        config=sqlserver_check._config,
        new_query_executor=capture_new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=mock.MagicMock(),
        databases=[db_with_quotes],
    )

    db_fragmentation_metrics._build_query_executors()

    assert len(captured_queries) == 1
    q = captured_queries[0]
    assert "DB_ID(?)" in q['query']
    assert q['params'] == (db_with_quotes,)


def test_sqlserver_db_fragmentation_object_names_uses_parameterized_queries(init_config, instance_docker_metrics):
    obj_with_quotes = "my_obj'; DROP TABLE foo; --"
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'db_fragmentation_metrics': {'enabled': True, 'enabled_tempdb': False},
    }
    instance_docker_metrics['db_fragmentation_object_names'] = [obj_with_quotes]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    captured_queries = []

    def capture_new_query_executor(queries, **kwargs):
        captured_queries.extend(queries)
        return mock.MagicMock()

    db_fragmentation_metrics = SqlserverDBFragmentationMetrics(
        config=sqlserver_check._config,
        new_query_executor=capture_new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=mock.MagicMock(),
        databases=['master'],
    )

    db_fragmentation_metrics._build_query_executors()

    assert len(captured_queries) == 1
    q = captured_queries[0]
    assert "IN (?)" in q['query']
    assert q['params'] == ('master', obj_with_quotes)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_db_fragmentation_metrics', [True, False])
@pytest.mark.parametrize('include_db_fragmentation_metrics_tempdb', [True, False])
@pytest.mark.parametrize(
    'db_fragmentation_object_names', [None, ['spt_fallback_db', 'spt_fallback_dev', 'spt_fallback_usg']]
)
@pytest.mark.parametrize('db_fragmentation_metrics_interval', [None, 600])
def test_sqlserver_db_fragmentation_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_db_fragmentation_metrics,
    include_db_fragmentation_metrics_tempdb,
    db_fragmentation_object_names,
    db_fragmentation_metrics_interval,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'db_fragmentation_metrics': {
            'enabled': include_db_fragmentation_metrics,
            'enabled_tempdb': include_db_fragmentation_metrics_tempdb,
        },
    }
    if db_fragmentation_metrics_interval:
        instance_docker_metrics['database_metrics']['db_fragmentation_metrics']['collection_interval'] = (
            db_fragmentation_metrics_interval
        )
    mocked_results = [
        [
            ('master', 'spt_fallback_db', 'dbo', 0, None, 0, 0.0, 0, 0.0),
            ('master', 'spt_fallback_dev', 'dbo', 0, None, 0, 0.0, 0, 0.0),
            ('master', 'spt_fallback_usg', 'dbo', 0, None, 0, 0.0, 0, 0.0),
            ('master', 'spt_monitor', 'dbo', 0, None, 1, 1.0, 1, 0.0),
            ('master', 'MSreplication_options', 'dbo', 0, None, 1, 1.0, 1, 0.0),
        ],
        [
            ('msdb', 'syscachedcredentials', 'dbo', 1, 'PK__syscache__F6D56B562DA81DC6', 0, 0.0, 0, 0.0),
            (
                'msdb',
                'syscollector_blobs_internal',
                'dbo',
                1,
                'PK_syscollector_blobs_internal_paremeter_name',
                0,
                0.0,
                0,
                0.0,
            ),
        ],
        [('datadog_test-1', 'ϑings', 'dbo', 1, 'thingsindex', 1, 1.0, 1, 0.0)],
    ]
    mocked_results_tempdb = [
        [('tempdb', '#TempExample__000000000008', 'dbo', 1, 'PK__#TempExa__3214EC278A26D67E', 1, 1.0, 1, 0.0)],
    ]

    if db_fragmentation_object_names:
        instance_docker_metrics['db_fragmentation_object_names'] = db_fragmentation_object_names
        mocked_results = [
            [
                ('master', 'spt_fallback_db', 'dbo', 0, None, 0, 0.0, 0, 0.0),
                ('master', 'spt_fallback_dev', 'dbo', 0, None, 0, 0.0, 0, 0.0),
                ('master', 'spt_fallback_usg', 'dbo', 0, None, 0, 0.0, 0, 0.0),
            ],
            [],
            [],
        ]
        mocked_results_tempdb = [[]]

    if include_db_fragmentation_metrics_tempdb:
        mocked_results += mocked_results_tempdb

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    execute_query_handler_mocked = mock.MagicMock()
    execute_query_handler_mocked.side_effect = mocked_results

    db_fragmentation_metrics = SqlserverDBFragmentationMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
        databases=AUTODISCOVERY_DBS + ['tempdb'],
    )

    if db_fragmentation_object_names:
        assert db_fragmentation_metrics.db_fragmentation_object_names == db_fragmentation_object_names

    expected_collection_interval = db_fragmentation_metrics_interval or db_fragmentation_metrics.collection_interval
    assert db_fragmentation_metrics.queries[0]['collection_interval'] == expected_collection_interval

    sqlserver_check._database_metrics = [db_fragmentation_metrics]

    dd_run_check(sqlserver_check)

    if not include_db_fragmentation_metrics:
        assert db_fragmentation_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            for row in result:
                database_name, object_name, schema, index_id, index_name, *metric_values = row
                metrics = zip(db_fragmentation_metrics.metric_names()[0], metric_values)
                expected_tags = [
                    f'db:{database_name}',
                    f'database_name:{database_name}',
                    f'object_name:{object_name}',
                    f'schema:{schema}',
                    f'index_id:{index_id}',
                    f'index_name:{index_name}',
                ] + tags
                for metric_name, metric_value in metrics:
                    aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)
                    if db_fragmentation_object_names:
                        for m in aggregator.metrics(metric_name):
                            tags_by_key = dict([t.split(':', 1) for t in m.tags])
                            assert tags_by_key['object_name'].lower() in db_fragmentation_object_names
                if not include_db_fragmentation_metrics_tempdb:
                    assert database_name != 'tempdb'

    # db_fragmentation_metrics should not be collected because the collection interval is not reached
    aggregator.reset()
    dd_run_check(sqlserver_check)
    for metric_name in db_fragmentation_metrics.metric_names()[0]:
        aggregator.assert_metric(metric_name, count=0)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_task_scheduler_metrics', [True, False])
def test_sqlserver_os_schedulers_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_task_scheduler_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'task_scheduler_metrics': {'enabled': include_task_scheduler_metrics},
    }

    mocked_results = [
        (0, 0, 4, 6, 4, 0, 0),
        (1, 0, 5, 7, 4, 0, 0),
        (2, 0, 5, 6, 5, 0, 0),
        (3, 0, 4, 6, 4, 0, 0),
        (4, 0, 4, 7, 3, 0, 0),
        (1048578, 0, 1, 1, 1, 0, 0),
        (5, 1, 5, 7, 4, 0, 0),
        (6, 1, 4, 6, 3, 0, 0),
        (7, 1, 4, 7, 4, 0, 0),
        (8, 1, 3, 5, 3, 0, 0),
        (9, 1, 4, 7, 3, 0, 0),
        (1048579, 1, 1, 1, 1, 0, 0),
        (1048576, 64, 2, 3, 1, 0, 0),
        (1048580, 0, 1, 1, 1, 0, 0),
        (1048581, 0, 1, 1, 1, 0, 0),
        (1048582, 0, 1, 1, 1, 0, 0),
        (1048583, 0, 1, 1, 1, 0, 0),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    os_schedulers_metrics = SqlserverOsSchedulersMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [os_schedulers_metrics]

    dd_run_check(sqlserver_check)

    if not include_task_scheduler_metrics:
        assert os_schedulers_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            scheduler_id, parent_node_id, *metric_values = result
            metrics = zip(os_schedulers_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'scheduler_id:{scheduler_id}',
                f'parent_node_id:{parent_node_id}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_task_scheduler_metrics', [True, False])
def test_sqlserver_os_tasks_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_task_scheduler_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'task_scheduler_metrics': {'enabled': include_task_scheduler_metrics},
    }
    mocked_results = [
        (0, 40, 0, 0, 0),
        (9, 46, 0, 0, 0),
        (3, 17, 0, 0, 0),
        (6, 14, 0, 0, 0),
        (1048580, 427, 89, 0, 0),
        (7, 353, 0, 0, 0),
        (1, 201, 3, 0, 0),
        (1048583, 4, 0, 0, 0),
        (4, 734, 0, 0, 0),
        (1048578, 5, 0, 0, 0),
        (5, 152, 12, 0, 0),
        (1048581, 429, 92, 0, 0),
        (2, 1590, 223, 0, 0),
        (1048582, 56, 0, 0, 0),
        (1048579, 5, 0, 0, 0),
        (1048576, 6, 0, 0, 0),
        (8, 150, 43, 0, 0),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    os_tasks_metrics = SqlserverOsTasksMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [os_tasks_metrics]

    dd_run_check(sqlserver_check)

    if not include_task_scheduler_metrics:
        assert os_tasks_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            scheduler_id, *metric_values = result
            metrics = zip(os_tasks_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'scheduler_id:{scheduler_id}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_master_files_metrics', [True, False])
def test_sqlserver_master_files_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_master_files_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'master_files_metrics': {'enabled': include_master_files_metrics},
    }
    mocked_results = [
        ('master', 'master', 1, 'data', '/var/opt/mssql/data/master.mdf', 'ONLINE', 4096, 0),
        ('master', 'master', 2, 'transaction_log', '/var/opt/mssql/data/mastlog.ldf', 'ONLINE', 512, 0),
        ('tempdb', 'tempdb', 1, 'data', '/var/opt/mssql/data/tempdb.mdf', 'ONLINE', 8192, 0),
        ('tempdb', 'tempdb', 2, 'transaction_log', '/var/opt/mssql/data/templog.ldf', 'ONLINE', 8192, 0),
        ('model', 'model', 1, 'data', '/var/opt/mssql/data/model.mdf', 'ONLINE', 8192, 0),
        ('model', 'model', 2, 'transaction_log', '/var/opt/mssql/data/modellog.ldf', 'ONLINE', 8192, 0),
        ('msdb', 'msdb', 1, 'data', '/var/opt/mssql/data/MSDBData.mdf', 'ONLINE', 13696, 0),
        ('msdb', 'msdb', 2, 'transaction_log', '/var/opt/mssql/data/MSDBLog.ldf', 'ONLINE', 512, 0),
        ('datadog_test', 'datadog_test', 1, 'data', '/var/opt/mssql/data/datadog_test.mdf', 'ONLINE', 8192, 0),
        (
            'datadog_test',
            'datadog_test',
            2,
            'transaction_log',
            '/var/opt/mssql/data/datadog_test_log.ldf',
            'ONLINE',
            8192,
            0,
        ),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    master_files_metrics = SqlserverMasterFilesMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [master_files_metrics]

    dd_run_check(sqlserver_check)

    if not include_master_files_metrics:
        assert master_files_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            db, database, file_id, file_type, file_location, database_files_state_desc, size, state = result
            size *= 8  # size is in pages, 1 page = 8 KB
            metrics = zip(master_files_metrics.metric_names()[0], [state, size])
            expected_tags = [
                f'db:{db}',
                f'database:{database}',
                f'file_id:{file_id}',
                f'file_type:{file_type}',
                f'file_location:{file_location}',
                f'database_files_state_desc:{database_files_state_desc}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_database_files_metrics', [True, False])
def test_sqlserver_database_files_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_database_files_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'db_files_metrics': {'enabled': include_database_files_metrics},
    }

    mocked_results = [
        [
            (1, 'data', '/var/opt/mssql/data/master.mdf', 'master', 'ONLINE', 4096, 0, 4096),
            (2, 'transaction_log', '/var/opt/mssql/data/mastlog.ldf', 'mastlog', 'ONLINE', 768, 0, 424),
        ],
        [
            (1, 'data', '/var/opt/mssql/data/MSDBData.mdf', 'MSDBData', 'ONLINE', 13696, 0, 13696),
            (2, 'transaction_log', '/var/opt/mssql/data/MSDBLog.ldf', 'MSDBLog', 'ONLINE', 512, 0, 432),
        ],
        [
            (1, 'data', '/var/opt/mssql/data/datadog_test.mdf', 'datadog_test', 'ONLINE', 8192, 0, 2624),
            (
                2,
                'transaction_log',
                '/var/opt/mssql/data/datadog_test_log.ldf',
                'datadog_test_log',
                'ONLINE',
                8192,
                0,
                488,
            ),
        ],
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    execute_query_handler_mocked = mock.MagicMock()
    execute_query_handler_mocked.return_value = [
        (db, db, *file_row)
        for db, database_rows in zip(AUTODISCOVERY_DBS, mocked_results)
        for file_row in database_rows
    ]

    database_files_metrics = SqlserverDatabaseFilesMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
        databases=AUTODISCOVERY_DBS,
    )

    sqlserver_check._database_metrics = [database_files_metrics]

    dd_run_check(sqlserver_check)

    if not include_database_files_metrics:
        assert database_files_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for db, result in zip(AUTODISCOVERY_DBS, mocked_results):
            for file_row in result:
                (
                    file_id,
                    file_type,
                    file_location,
                    file_name,
                    database_files_state_desc,
                    size,
                    space_used,
                    state,
                ) = file_row
                size *= 8  # size is in pages, 1 page = 8 KB
                space_used *= 8  # space_used is in pages, 1 page = 8 KB
                metrics = zip(database_files_metrics.metric_names()[0], [state, size, space_used])
                expected_tags = [
                    f'db:{db}',
                    f'database:{db}',
                    f'file_id:{file_id}',
                    f'file_type:{file_type}',
                    f'file_location:{file_location}',
                    f'file_name:{file_name}',
                    f'database_files_state_desc:{database_files_state_desc}',
                ] + tags
                for metric_name, metric_value in metrics:
                    aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.parametrize('database_count', [1, 1000])
def test_database_files_metrics_batch_count_is_bounded(instance_docker_metrics, database_count):
    instance_docker_metrics['database_metrics'] = {'db_files_metrics': {'enabled': True}}
    sqlserver_check = SQLServer(CHECK_NAME, {}, [instance_docker_metrics])
    new_query_executor = mock.MagicMock()
    database_files_metrics = SqlserverDatabaseFilesMetrics(
        config=sqlserver_check._config,
        new_query_executor=new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=mock.MagicMock(),
        databases=[f'database_{index}' for index in range(database_count)],
    )

    query_executors = database_files_metrics._build_query_executors()

    assert len(query_executors) == 1
    new_query_executor.assert_called_once()
    query = new_query_executor.call_args.args[0][0]
    assert query['params'][0].count('<database>') == database_count
    assert new_query_executor.call_args.kwargs['executor'].keywords == {'fetch_multiple_results': True}


def test_database_files_metrics_keep_database_scoped_queries_on_azure_sql_database(instance_docker_metrics):
    instance_docker_metrics['database_metrics'] = {'db_files_metrics': {'enabled': True}}
    sqlserver_check = SQLServer(CHECK_NAME, {}, [instance_docker_metrics])
    new_query_executor = mock.MagicMock()
    database_files_metrics = SqlserverDatabaseFilesMetrics(
        config=sqlserver_check._config,
        new_query_executor=new_query_executor,
        server_static_info={**STATIC_SERVER_INFO, STATIC_INFO_ENGINE_EDITION: ENGINE_EDITION_SQL_DATABASE},
        execute_query_handler=mock.MagicMock(),
        databases=['database_1', 'database_2'],
    )

    query_executors = database_files_metrics._build_query_executors()

    assert len(query_executors) == 2
    executors = [call.kwargs['executor'] for call in new_query_executor.call_args_list]
    assert [executor.keywords for executor in executors] == [{'db': 'database_1'}, {'db': 'database_2'}]


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_table_size_metrics', [True, False])
def test_sqlserver_table_size_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_table_size_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'table_size_metrics': {'enabled': include_table_size_metrics},
    }

    mocked_results = [
        ('table1', 'dbo', 'master', 100, 1024, 500, 200),
        ('table2', 'dbo', 'master', 100, 1024, 500, 200),
        ('table3', 'dbo', 'master', 100, 1024, 500, 200),
        ('table4', 'dbo', 'datadog_test-1', 100, 1024, 500, 200),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    sqlserver_check.databases = {Database(db) for db in AUTODISCOVERY_DBS}

    execute_query_handler_mocked = mock.MagicMock()
    execute_query_handler_mocked.return_value = mocked_results

    table_size_metrics = SqlserverTableSizeMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
        databases=AUTODISCOVERY_DBS,
    )

    sqlserver_check._database_metrics = [table_size_metrics]

    dd_run_check(sqlserver_check)

    if not include_table_size_metrics:
        assert table_size_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for mock_row in mocked_results:
            table_name, schema, database, *metric_values = mock_row
            metrics = zip(table_size_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'table:{table_name}',
                f'schema:{schema}',
                f'database:{database}',
            ] + tags
            # check that the aggregator got the mocked metrics
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    'table_names, expected_tables',
    [
        pytest.param([], {'table1', 'table2'}, id='unbounded'),
        pytest.param(['table1'], {'table1'}, id='bounded'),
    ],
)
def test_sqlserver_table_size_metrics_table_names(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    table_names,
    expected_tables,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'table_size_metrics': {'enabled': True},
    }
    instance_docker_metrics['table_size_table_names'] = table_names
    mocked_results = [
        ('table1', 'dbo', 'master', 100, 1024, 500, 200),
        ('table2', 'dbo', 'master', 200, 2048, 1000, 400),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None, params=None):
        if table_names:
            assert "WHERE t.name IN (?)" in query
            assert params == tuple(table_names)
            return [row for row in mocked_results if row[0] in params]
        assert "WHERE t.name IN" not in query
        assert params is None
        return mocked_results

    table_size_metrics = SqlserverTableSizeMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
        databases=['master'],
    )
    sqlserver_check._database_metrics = [table_size_metrics]

    dd_run_check(sqlserver_check)

    for metric_name in table_size_metrics.metric_names()[0]:
        emitted_tables = {
            tag.split(':', 1)[1]
            for metric in aggregator.metrics(metric_name)
            for tag in metric.tags
            if tag.startswith('table:')
        }
        assert emitted_tables == expected_tables


@pytest.mark.parametrize(
    'metrics_class, database_metrics_config, table_names_option, table_name_filter',
    [
        pytest.param(
            SqlserverIndexUsageMetrics,
            {'index_usage_metrics': {'enabled': True, 'enabled_tempdb': False}},
            'index_usage_table_names',
            'WHERE o.name IN',
            id='index-usage',
        ),
        pytest.param(
            SqlserverTableSizeMetrics,
            {'table_size_metrics': {'enabled': True}},
            'table_size_table_names',
            'WHERE t.name IN',
            id='table-size',
        ),
    ],
)
def test_table_name_filters_stay_within_parameter_limit(
    init_config,
    instance_docker_metrics,
    metrics_class,
    database_metrics_config,
    table_names_option,
    table_name_filter,
):
    table_names = [f'table_{n}' for n in range(SQLSERVER_PARAMETER_LIMIT + 1)]
    instance_docker_metrics['database_metrics'] = database_metrics_config
    instance_docker_metrics[table_names_option] = table_names
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    query_configs = []

    def new_query_executor(queries: list[dict], **_kwargs) -> mock.Mock:
        query_configs.extend(queries)
        return mock.Mock()

    metrics = metrics_class(
        config=sqlserver_check._config,
        new_query_executor=new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=mock.Mock(),
        databases=['master'],
    )

    assert len(metrics._build_query_executors()) == 1
    assert [len(query['params']) for query in query_configs] == [SQLSERVER_PARAMETER_LIMIT, 1]
    assert [name for query in query_configs for name in query['params']] == table_names
    assert all(table_name_filter in query['query'] for query in query_configs)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('include_database_files_metrics', [True, False])
def test_sqlserver_database_stats_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    include_database_files_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'db_stats_metrics': {'enabled': include_database_files_metrics},
    }

    mocked_results = [
        ('master', 'master', 'ONLINE', 'SIMPLE', 0, 0, False, False, False),
        ('tempdb', 'tempdb', 'ONLINE', 'SIMPLE', 0, 0, False, False, False),
        ('model', 'model', 'ONLINE', 'FULL', 0, 0, False, False, False),
        ('msdb', 'msdb', 'ONLINE', 'SIMPLE', 0, 0, False, False, False),
        ('datadog_test', 'datadog_test', 'ONLINE', 'FULL', 0, 0, False, False, False),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    database_stats_metrics = SqlserverDatabaseStatsMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    sqlserver_check._database_metrics = [database_stats_metrics]

    dd_run_check(sqlserver_check)

    if not include_database_files_metrics:
        assert database_stats_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            (
                db,
                database,
                database_state_desc,
                database_recovery_model_desc,
                *metric_values,
            ) = result
            metrics = zip(database_stats_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'db:{db}',
                f'database:{database}',
                f'database_state_desc:{database_state_desc}',
                f'database_recovery_model_desc:{database_recovery_model_desc}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('database_backup_metrics_interval', [None, 600])
@pytest.mark.parametrize('include_database_backup_metrics', [True, False])
def test_sqlserver_database_backup_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    database_backup_metrics_interval,
    include_database_backup_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'db_backup_metrics': {'enabled': include_database_backup_metrics},
    }
    if database_backup_metrics_interval:
        instance_docker_metrics['database_metrics']['db_backup_metrics']['collection_interval'] = (
            database_backup_metrics_interval
        )

    mocked_results = [
        ('master', 'master', 0),
        ('model', 'model', 2),
        ('msdb', 'msdb', 0),
        ('tempdb', 'tempdb', 0),
        ('datadog_test-1', 'datadog_test-1', 10),
    ]

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        return mocked_results

    database_backup_metrics = SqlserverDatabaseBackupMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    expected_collection_interval = database_backup_metrics_interval or database_backup_metrics.collection_interval
    assert database_backup_metrics.queries[0]['collection_interval'] == expected_collection_interval

    sqlserver_check._database_metrics = [database_backup_metrics]

    dd_run_check(sqlserver_check)
    if not include_database_backup_metrics:
        assert database_backup_metrics.enabled is False
    else:
        tags = sqlserver_check._config.tags + [
            "database_hostname:{}".format("stubbed.hostname"),
            "database_instance:{}".format("stubbed.hostname"),
            "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
            "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
        ]
        for result in mocked_results:
            db, database, *metric_values = result
            metrics = zip(database_backup_metrics.metric_names()[0], metric_values)
            expected_tags = [
                f'db:{db}',
                f'database:{database}',
            ] + tags
            for metric_name, metric_value in metrics:
                aggregator.assert_metric(metric_name, value=metric_value, tags=expected_tags)

        # database_backup_metrics should not be collected because the collection interval is not reached
        aggregator.reset()
        dd_run_check(sqlserver_check)
        for metric_name in database_backup_metrics.metric_names()[0]:
            aggregator.assert_metric(metric_name, count=0)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize(
    'config_options',
    [
        {'include_xe_metrics': True},
        {'deadlocks_collection': {'enabled': True}},
    ],
)
def test_sqlserver_xe_session_metrics(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
    config_options,
):
    modified_instance = deepcopy(instance_docker_metrics)
    for key, value in config_options.items():
        modified_instance[key] = value
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [modified_instance])
    dd_run_check(sqlserver_check)
    expected_tags = sqlserver_check._config.tags + [
        "database_hostname:{}".format("stubbed.hostname"),
        "database_instance:{}".format("stubbed.hostname"),
        "dd.internal.resource:database_instance:{}".format("stubbed.hostname"),
        "sqlserver_servername:{}".format(sqlserver_check.static_info_cache[STATIC_INFO_SERVERNAME].lower()),
    ]
    expected_tags.append('session_name:datadog')
    aggregator.assert_metric("sqlserver.xe.session_status", value=1, tags=expected_tags)


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_sqlserver_database_metrics_defaults(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    include_defaults = {
        SqlserverAoMetrics: False,
        SqlserverAvailabilityGroupsMetrics: False,
        SqlserverAvailabilityReplicasMetrics: False,
        SqlserverDatabaseBackupMetrics: True,
        SqlserverDatabaseFilesMetrics: True,
        SqlserverDatabaseReplicationStatsMetrics: False,
        SqlserverDatabaseStatsMetrics: True,
        SqlserverDBFragmentationMetrics: False,
        SqlserverFciMetrics: False,
        SqlserverFileStatsMetrics: True,
        SqlserverIndexUsageMetrics: True,
        SqlserverMasterFilesMetrics: False,
        SqlserverOsSchedulersMetrics: False,
        SqlserverOsTasksMetrics: False,
        SqlserverPrimaryLogShippingMetrics: False,
        SqlserverSecondaryLogShippingMetrics: False,
        SqlserverServerStateMetrics: True,
        SqlserverTempDBFileSpaceUsageMetrics: True,
    }
    instance_docker_metrics['database_autodiscovery'] = True

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    for metric, enabled in include_defaults.items():
        database_metrics = metric(
            config=sqlserver_check._config,
            new_query_executor=sqlserver_check._new_query_executor,
            server_static_info=STATIC_SERVER_INFO,
            execute_query_handler=None,
            databases=AUTODISCOVERY_DBS,
        )
        assert database_metrics.enabled == enabled


@pytest.mark.unit
def test_sqlserver_database_metrics_init(
    init_config,
    instance_docker_metrics,
):
    instance_docker_metrics['database_autodiscovery'] = True
    instance_docker_metrics['database_metrics'] = {
        'index_usage_metrics': {
            'enabled': True,
            'enabled_tempdb': False,
        },
    }

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    sqlserver_check.databases = {Database(db) for db in AUTODISCOVERY_DBS + ['tempdb']}
    assert sqlserver_check.database_metrics is not None

    index_usage_metrics = [
        metric for metric in sqlserver_check.database_metrics if isinstance(metric, SqlserverIndexUsageMetrics)
    ]
    assert len(index_usage_metrics) == 1
    assert index_usage_metrics[0].enabled is True
    assert 'tempdb' not in index_usage_metrics[0].databases

    database_file_metrics = [
        metric for metric in sqlserver_check.database_metrics if isinstance(metric, SqlserverDatabaseFilesMetrics)
    ]
    assert len(database_file_metrics) == 1
    assert database_file_metrics[0].enabled is True
    assert 'tempdb' in database_file_metrics[0].databases


@pytest.mark.unit
@pytest.mark.parametrize('failed_batches', [1, 2])
def test_database_metric_query_failures_warn_without_stopping_collection(
    aggregator,
    init_config,
    instance_docker_metrics,
    failed_batches: int,
):
    databases = ['first', 'second', 'third']
    failing_databases = set(databases[:failed_batches])
    queries = [
        {
            'name': 'sys.databases',
            'query': 'SELECT name, state FROM sys.databases WHERE name = ?',
            'params': (database,),
            'columns': [{'name': 'db', 'type': 'tag'}, {'name': 'database.state', 'type': 'gauge'}],
        }
        for database in databases
    ]

    def execute_query(query: str, params: tuple[str, ...]) -> list[tuple[str, int]]:
        database = params[0]
        if database in failing_databases:
            raise RuntimeError('Database metric query failed')
        return [(database, 0)]

    check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    executor = check._new_query_executor(queries, execute_query)
    executor.compile_queries()
    executor.execute()

    for database in databases[failed_batches:]:
        aggregator.assert_metric_has_tag('sqlserver.database.state', f'db:{database}')
    warnings = check.get_warnings()
    assert len(warnings) == 1
    assert 'sys.databases' in warnings[0]

    failing_databases.clear()
    aggregator.reset()
    executor.execute()

    for database in databases:
        aggregator.assert_metric_has_tag('sqlserver.database.state', f'db:{database}')
    assert check.get_warnings() == []


@pytest.mark.unit
def test_database_metric_operation_tags_are_not_metric_tags(aggregator, init_config, instance_docker_metrics):
    query = {
        'name': 'test_query',
        'query': 'SELECT 1',
        'columns': [{'name': 'test.metric', 'type': 'gauge'}],
    }
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    query_executor = sqlserver_check._new_query_executor(
        [query],
        mock.MagicMock(return_value=[[1]]),
        extra_tags=['metric:test'],
        track_operation_time=True,
        operation_tags=['database:test'],
    )
    query_executor.compile_queries()
    query_executor.execute()

    metric = aggregator.metrics('sqlserver.test.metric')[0]
    assert 'metric:test' in metric.tags
    assert 'database:test' not in metric.tags

    operation_time = aggregator.metrics('dd.sqlserver.operation.time')[0]
    assert 'operation:test_query' in operation_time.tags
    assert 'database:test' in operation_time.tags
    assert 'metric:test' not in operation_time.tags


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_database_metric_operation_time_tracks_enabled_collectors(
    aggregator,
    dd_run_check,
    init_config,
    instance_docker_metrics,
):
    instance_docker_metrics['database_metrics'] = {
        'file_stats_metrics': {'enabled': False},
        'task_scheduler_metrics': {'enabled': True},
    }
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])
    sqlserver_check._database_metrics = [
        sqlserver_check._new_database_metric_executor(metric_class)
        for metric_class in (SqlserverFileStatsMetrics, SqlserverOsSchedulersMetrics, SqlserverOsTasksMetrics)
    ]

    dd_run_check(sqlserver_check)

    operation_tags = sqlserver_check.debug_stats_kwargs()['tags']
    for operation in ('sys.dm_os_schedulers', 'sys.dm_os_tasks'):
        aggregator.assert_metric(
            'dd.sqlserver.operation.time',
            tags=[f'operation:{operation}'] + operation_tags,
            hostname=sqlserver_check.resolved_hostname,
            count=1,
        )
    aggregator.assert_metric(
        'dd.sqlserver.operation.time',
        tags=['operation:sys.dm_io_virtual_file_stats'] + operation_tags,
        hostname=sqlserver_check.resolved_hostname,
        count=0,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    'dbm, configured, expected',
    [
        (True, None, True),
        (False, None, False),
        (True, False, False),
        (False, True, True),
    ],
)
def test_cpu_metrics_enabled_by_default_only_with_dbm(init_config, instance_docker_metrics, dbm, configured, expected):
    instance_docker_metrics['dbm'] = dbm
    if configured is not None:
        instance_docker_metrics['database_metrics'] = {'cpu_metrics': {'enabled': configured}}

    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    assert sqlserver_check._config.database_metrics_config['cpu_metrics']['enabled'] is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    'engine_edition, major_version, expected',
    [
        (ENGINE_EDITION_STANDARD, 13, True),
        (ENGINE_EDITION_ENTERPRISE, 16, True),
        (ENGINE_EDITION_EXPRESS, 15, True),
        (ENGINE_EDITION_AZURE_MANAGED_INSTANCE, 12, True),
        (ENGINE_EDITION_ENTERPRISE, 12, False),
        (ENGINE_EDITION_SQL_DATABASE, 16, False),
        (ENGINE_EDITION_AZURE_SYNAPSE_ANALYTICS, 16, False),
        (ENGINE_EDITION_AZURE_SYNAPSE_SERVERLESS_POOL, 16, False),
        (None, None, False),
    ],
)
def test_cpu_metrics_gating(init_config, instance_docker_metrics, engine_edition, major_version, expected):
    instance_docker_metrics['database_metrics'] = {'cpu_metrics': {'enabled': True}}
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    cpu_metrics = SqlserverCpuMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info={
            STATIC_INFO_ENGINE_EDITION: engine_edition,
            STATIC_INFO_MAJOR_VERSION: major_version,
        },
        execute_query_handler=None,
    )

    assert cpu_metrics.enabled is expected


@pytest.mark.unit
def test_cpu_metrics_emitted_per_instance(aggregator, init_config, instance_docker_metrics):
    instance_docker_metrics['database_metrics'] = {'cpu_metrics': {'enabled': True}}
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    def execute_query_handler_mocked(query, db=None):
        if 'sys.dm_os_schedulers' in query:
            return [(52000, 340, 8)]
        return [(910,)]

    cpu_metrics = SqlserverCpuMetrics(
        config=sqlserver_check._config,
        new_query_executor=sqlserver_check._new_query_executor,
        server_static_info=STATIC_SERVER_INFO,
        execute_query_handler=execute_query_handler_mocked,
    )

    cpu_metrics.execute()

    tags = sqlserver_check.tag_manager.get_tags()
    expected = [
        ('sqlserver.cpu.usage_ms', 52000, aggregator.MONOTONIC_COUNT),
        ('sqlserver.cpu.scheduler_delay_ms', 340, aggregator.MONOTONIC_COUNT),
        ('sqlserver.cpu.online_schedulers', 8, aggregator.GAUGE),
        ('sqlserver.cpu.signal_wait_ms', 910, aggregator.MONOTONIC_COUNT),
    ]
    for metric_name, value, metric_type in expected:
        aggregator.assert_metric(metric_name, value=value, tags=tags, metric_type=metric_type, count=1)
    aggregator.assert_all_metrics_covered()


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_cpu_metrics_collected(aggregator, dd_run_check, init_config, instance_docker_metrics):
    instance_docker_metrics['database_metrics'] = {'cpu_metrics': {'enabled': True}}
    sqlserver_check = SQLServer(CHECK_NAME, init_config, [instance_docker_metrics])

    dd_run_check(sqlserver_check)
    dd_run_check(sqlserver_check)

    for metric_name in CPU_METRICS:
        aggregator.assert_metric(metric_name, count=2)

    usage = [m.value for m in aggregator.metrics('sqlserver.cpu.usage_ms')]
    assert 0 < usage[0] <= usage[1]

    cpu_count = aggregator.metrics('sqlserver.server.cpu_count')[-1].value
    online_schedulers = aggregator.metrics('sqlserver.cpu.online_schedulers')[-1].value
    assert online_schedulers == cpu_count
