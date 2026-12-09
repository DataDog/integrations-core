# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
import pytest

from datadog_checks.postgres.config import build_config
from datadog_checks.postgres.metrics_cache import PostgresMetricsCache
from datadog_checks.postgres.util import (
    COMMON_METRICS,
    DBM_MIGRATED_METRICS,
    NEWER_92_METRICS,
    REPLICATION_METRICS_9_1,
    REPLICATION_METRICS_10,
)
from datadog_checks.postgres.version_utils import V9_1, V9_2, V10

COMMON_AND_MAIN_CHECK_METRICS = dict(COMMON_METRICS, **DBM_MIGRATED_METRICS)


@pytest.mark.unit
@pytest.mark.parametrize(
    'version, is_aurora, expected_metrics',
    [
        pytest.param(V10, False, REPLICATION_METRICS_10),
        pytest.param(V10, True, {}),
        pytest.param(V9_1, False, REPLICATION_METRICS_9_1),
        pytest.param(V9_2, True, {}),
    ],
)
def test_aurora_replication_metrics(pg_instance, version, is_aurora, expected_metrics, integration_check):
    check = integration_check(pg_instance)
    check.warning = print
    config, _ = build_config(check=check)
    cache = PostgresMetricsCache(config)
    replication_metrics = cache.get_replication_metrics(version, is_aurora)
    assert replication_metrics == expected_metrics


@pytest.mark.unit
@pytest.mark.parametrize(
    'version, is_dbm_enabled, expected_metrics',
    [
        pytest.param(V10, True, dict(COMMON_METRICS, **NEWER_92_METRICS)),
        pytest.param(V10, False, dict(COMMON_AND_MAIN_CHECK_METRICS, **NEWER_92_METRICS)),
        pytest.param(V9_1, True, COMMON_METRICS),
        pytest.param(V9_1, False, COMMON_AND_MAIN_CHECK_METRICS),
        pytest.param(V9_2, True, dict(COMMON_METRICS, **NEWER_92_METRICS)),
        pytest.param(V9_2, False, dict(COMMON_AND_MAIN_CHECK_METRICS, **NEWER_92_METRICS)),
    ],
)
def test_dbm_enabled_conn_metric(pg_instance, version, is_dbm_enabled, expected_metrics, integration_check):
    pg_instance['dbm'] = is_dbm_enabled
    pg_instance['collect_database_size_metrics'] = False
    check = integration_check(pg_instance)
    check.warning = print
    config, _ = build_config(check=check)
    assert config.collect_database_size_metrics is False
    cache = PostgresMetricsCache(config)
    instance_metrics = cache.get_instance_metrics(version)
    assert instance_metrics['metrics'] == expected_metrics


@pytest.mark.unit
def test_instance_metrics_joins_pg_database_by_oid(pg_instance, integration_check):
    """Instance metrics join pg_database by OID and pass pd.oid to pg_database_size."""
    pg_instance['collect_database_size_metrics'] = True
    check = integration_check(pg_instance)
    config, _ = build_config(check=check)
    cache = PostgresMetricsCache(config)

    instance_metrics = cache.get_instance_metrics(V10)
    assert 'JOIN pg_database pd ON psd.datid = pd.oid' in instance_metrics['query']
    assert 'pg_database_size(pd.oid) as pg_database_size' in instance_metrics['metrics']
