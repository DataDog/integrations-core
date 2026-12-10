# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Dashboard-driven telemetry validation for the Dogbase integration.

Validates two layers:
1. Static contract (unit): every metric referenced by `assets/dashboards/overview.json`
   is declared in `metadata.csv` with a valid backend type, and count/rate modifiers
   match the declared type.
2. Live telemetry (integration): against a real ClickHouse wire-protocol backend,
   every core dashboard metric is emitted with required tags (`server`, `port`, `db`,
   `database_instance`, `database_hostname`, `hosting_type`) and all DBM intake streams
   emit valid payloads.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import clickhouse_connect
import pytest

from datadog_checks.dogbase import DogbaseCheck

INTEGRATION_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_PATH = INTEGRATION_ROOT / 'assets' / 'dashboards' / 'overview.json'
METADATA_PATH = INTEGRATION_ROOT / 'metadata.csv'

# Matches Datadog metric queries such as `sum:dogbase.events.Query.count{...}.as_rate()`
_METRIC_QUERY_RE = re.compile(r'(?:avg|sum|min|max|count):(?P<metric>dogbase\.[A-Za-z0-9_.]+)\{')

# Core dashboard metrics expected on every healthy Dogbase / ClickHouse-protocol check run
CORE_DASHBOARD_METRICS = {
    'dogbase.can_connect',
    'dogbase.asynchronous_metrics.Uptime',
    'dogbase.asynchronous_metrics.NumberOfDatabases',
    'dogbase.asynchronous_metrics.NumberOfTables',
    'dogbase.metrics.Query',
    'dogbase.metrics.HTTPConnection',
    'dogbase.metrics.MemoryTracking',
    'dogbase.events.Query.count',
    'dogbase.events.SelectQuery.count',
}


def _iter_dashboard_queries(widget: dict):
    definition = widget.get('definition', {})
    for req in definition.get('requests', []):
        for q in req.get('queries', []):
            if q.get('data_source') == 'metrics' and 'query' in q:
                yield definition.get('title', '<untitled>'), q['query']
    for child in definition.get('widgets', []):
        yield from _iter_dashboard_queries(child)


def _load_metadata() -> dict[str, str]:
    with METADATA_PATH.open(encoding='utf-8') as f:
        return {row['metric_name']: row['metric_type'] for row in csv.DictReader(f)}


@pytest.mark.unit
def test_dashboard_metrics_match_metadata_and_modifiers():
    """Every metric queried in overview.json exists in metadata.csv with compatible query modifiers."""
    dashboard = json.loads(DASHBOARD_PATH.read_text(encoding='utf-8'))
    metadata = _load_metadata()

    discovered_metrics: set[str] = set()
    for top_widget in dashboard.get('widgets', []):
        for widget_title, query in _iter_dashboard_queries(top_widget):
            match = _METRIC_QUERY_RE.search(query)
            assert match is not None, f'Could not parse dogbase metric from widget {widget_title!r}: {query!r}'
            metric_name = match.group('metric')
            discovered_metrics.add(metric_name)

            assert metric_name in metadata, f'Widget {widget_title!r} queries undeclared metric {metric_name!r}'
            metric_type = metadata[metric_name]
            assert metric_type in {'gauge', 'count', 'rate'}, (
                f'Metric {metric_name!r} has invalid backend type {metric_type!r}'
            )

            if metric_type == 'count':
                assert '.as_rate()' in query or '.as_count()' in query, (
                    f'Count metric {metric_name!r} in widget {widget_title!r} must use .as_rate() or .as_count()'
                )

    assert len(discovered_metrics) >= 20, f'Expected rich dashboard coverage, found only {len(discovered_metrics)}'
    assert 'dogbase.can_connect' in discovered_metrics


@pytest.mark.unit
def test_dashboard_template_variables_and_structure():
    """Dashboard exposes host, database_instance, and hosting_type template variables and valid layout."""
    dashboard = json.loads(DASHBOARD_PATH.read_text(encoding='utf-8'))
    assert dashboard['layout_type'] == 'ordered'
    var_names = {tv['name'] for tv in dashboard.get('template_variables', [])}
    assert {'host', 'database_instance', 'hosting_type'}.issubset(var_names)
    assert len(dashboard.get('widgets', [])) >= 4


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
def test_dashboard_metrics_and_dbm_telemetry_end_to_end(aggregator, instance, dd_run_check):
    """Validates that core dashboard metrics and DBM telemetry streams are emitted end-to-end."""
    dbm_config = dict(instance)
    dbm_config.update(
        {
            'dbm': True,
            'use_legacy_queries': False,
            'use_advanced_queries': True,
            'query_metrics': {'enabled': True, 'run_sync': True, 'collection_interval': 60},
            'query_samples': {'enabled': True, 'run_sync': True, 'collection_interval': 1},
            'query_completions': {'enabled': True, 'run_sync': True, 'collection_interval': 60},
            'query_errors': {'enabled': True, 'run_sync': True, 'collection_interval': 60},
            'schema_metrics': {'enabled': True, 'run_sync': True, 'collection_interval': 60},
            'collect_schemas': {'enabled': True, 'run_sync': True, 'collection_interval': 600},
            'parts_and_merges': {'enabled': True, 'run_sync': True, 'collection_interval': 60},
        }
    )

    client = clickhouse_connect.get_client(
        host=dbm_config['server'],
        port=dbm_config['port'],
        username=dbm_config['username'],
        password=dbm_config['password'],
    )
    # Generate representative SQL activity (success + intentional error) before check runs.
    client.command('SELECT count() FROM system.tables WHERE database = \'default\'')
    try:
        client.command('SELECT * FROM nonexistent_dogbase_validation_table')
    except Exception:
        pass
    client.command('SYSTEM FLUSH LOGS')

    check = DogbaseCheck('dogbase', {}, [dbm_config])
    # Two check cycles ensure monotonic_gauge counts (.count) and checkpointed query_log streams flush.
    dd_run_check(check)
    client.command('SELECT name FROM system.databases LIMIT 5')
    client.command('SYSTEM FLUSH LOGS')
    dd_run_check(check)

    # 1. Verify every core dashboard metric is emitted with required identity tags.
    required_tag_prefixes = ('server:', 'port:', 'db:', 'database_instance:', 'database_hostname:', 'hosting_type:')
    for metric in sorted(CORE_DASHBOARD_METRICS):
        aggregator.assert_metric(metric, at_least=1)
        for prefix in required_tag_prefixes:
            aggregator.assert_metric_has_tag_prefix(metric, prefix, at_least=1)

    # 2. Verify connectivity gauge is 1 and zero legacy service checks are submitted.
    aggregator.assert_metric('dogbase.can_connect', value=1, at_least=1)
    assert aggregator.service_checks('dogbase.can_connect') == []

    # 3. Verify DBM telemetry streams: metadata, query metrics, samples/completions, health.
    dbm_metadata = aggregator.get_event_platform_events('dbm-metadata')
    assert any(e.get('kind') == 'database_instance' and e.get('dbms') == 'dogbase' for e in dbm_metadata)
    assert any(e.get('kind') == 'dogbase_databases' for e in dbm_metadata)

    dbm_metrics = aggregator.get_event_platform_events('dbm-metrics')
    assert len(dbm_metrics) >= 1
    assert any(e.get('dogbase_rows') for e in dbm_metrics)

    dbm_samples = aggregator.get_event_platform_events('dbm-samples')
    assert len(dbm_samples) >= 1

    dbm_health = aggregator.get_event_platform_events('dbm-health')
    assert len(dbm_health) >= 1
