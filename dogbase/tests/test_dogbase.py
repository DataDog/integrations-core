# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import pytest

from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.dogbase import DogbaseCheck
from datadog_checks.dogbase.utils import CLUSTER_TAG, HOSTING_TYPE_TAG

from . import common
from .common import DOGBASE_PROTOCOL_VERSION

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures('dd_environment')]


def test_check(aggregator, instance, dd_run_check):
    check = DogbaseCheck('dogbase', {}, [instance])
    dd_run_check(check)
    server_tag = 'server:{}'.format(instance['server'])
    port_tag = 'port:{}'.format(instance['port'])
    metrics = common.get_metrics(DOGBASE_PROTOCOL_VERSION)
    db_hostname_tag = 'database_hostname:{}'.format(check.database_hostname)
    db_instance_tag = 'database_instance:{}:{}:default'.format(instance['server'], instance['port'])

    for metric in metrics:
        aggregator.assert_metric_has_tags(
            metric, [port_tag, server_tag, 'db:default', 'foo:bar', db_hostname_tag, db_instance_tag], at_least=1
        )

    for metric in common.get_optional_metrics(DOGBASE_PROTOCOL_VERSION):
        aggregator.assert_metric(metric, at_least=0)

    aggregator.assert_metric('dogbase.can_connect', value=1, count=1)
    assert aggregator.service_checks('dogbase.can_connect') == []
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics(), check_submission_type=True)


def test_custom_queries(aggregator, instance, dd_run_check):
    instance['custom_queries'] = [
        {
            'tags': ['test:dogbase'],
            'query': 'SELECT COUNT(*) FROM system.settings WHERE changed',
            'columns': [{'name': 'settings.changed', 'type': 'gauge'}],
        }
    ]

    check = DogbaseCheck('dogbase', {}, [instance])
    dd_run_check(check)

    expected_tags = [
        'server:{}'.format(instance['server']),
        'port:{}'.format(instance['port']),
        'db:default',
        'foo:bar',
        'test:dogbase',
        'database_hostname:{}'.format(check.database_hostname),
        'database_instance:{}:{}:default'.format(instance['server'], instance['port']),
        '{}:{}'.format(HOSTING_TYPE_TAG, check.hosting_type),
    ]
    # Dogbase ships a built-in is_local `default` cluster on some versions (and Cloud reports one
    # too), so every metric carries the dogbase_cluster tag when a cluster resolves.
    if check.cluster_name:
        expected_tags.append('{}:{}'.format(CLUSTER_TAG, check.cluster_name))

    aggregator.assert_metric('dogbase.settings.changed', metric_type=0, tags=expected_tags)


@pytest.mark.skipif(
    common.is_legacy(DOGBASE_PROTOCOL_VERSION),
    reason='`system.errors` is collected only via advanced queries, which legacy Dogbase versions do not support',
)
def test_errors_raised_metric(aggregator, instance, dd_run_check):
    from .conftest import get_dogbase_client

    client = get_dogbase_client(
        host=instance['server'],
        port=instance['port'],
        username=instance['username'],
        password=instance['password'],
    )
    try:
        client.query('SELECT something FROM system.tables')
    except Exception:
        pass

    check = DogbaseCheck('dogbase', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('dogbase.errors.raised', at_least=1)
    for sample in aggregator.metrics('dogbase.errors.raised'):
        tag_keys = {t.split(':', 1)[0] for t in sample.tags}
        assert {'error_name', 'error_code', 'remote'}.issubset(tag_keys), sample.tags


@pytest.mark.skipif(DOGBASE_PROTOCOL_VERSION == 'latest', reason='Version `latest` is ever-changing, skipping')
def test_version_metadata(instance, datadog_agent, dd_run_check):
    check = DogbaseCheck('dogbase', {}, [instance])
    check.check_id = 'test:123'
    dd_run_check(check)

    datadog_agent.assert_metadata(
        'test:123', {'version.scheme': 'calver', 'version.year': DOGBASE_PROTOCOL_VERSION.split(".")[0]}
    )


@pytest.mark.parametrize('reported_hostname', [None, 'forced-dogbase-host'])
def test_database_instance_metadata(aggregator, instance, datadog_agent, dd_run_check, reported_hostname):
    """Test that database_instance metadata is sent correctly."""
    if reported_hostname:
        instance['reported_hostname'] = reported_hostname

    check = DogbaseCheck('dogbase', {}, [instance])
    check.check_id = 'test:456'
    dd_run_check(check)

    # Get database monitoring metadata events
    dbm_metadata = aggregator.get_event_platform_events("dbm-metadata")

    # Find the database_instance event
    event = next((e for e in dbm_metadata if e['kind'] == 'database_instance'), None)

    assert event is not None, "database_instance metadata event should be sent"
    assert event['dbms'] == 'dogbase'
    assert event['kind'] == 'database_instance'
    assert event['database_instance'] == check.database_identifier
    # database_hostname always reports the resolved host, independent of the reported_hostname override
    assert event['database_hostname'] == check.database_hostname
    # host follows the reported_hostname override when one is configured
    assert event['host'] == check.reported_hostname
    if reported_hostname:
        assert event['host'] == reported_hostname
        assert event['database_hostname'] != reported_hostname
    assert event['collection_interval'] == 300
    assert 'metadata' in event
    assert 'dbm' in event['metadata']
    assert 'connection_host' in event['metadata']
    assert event['metadata']['connection_host'] == instance['server']
    assert event['metadata']['hosting_type'] == check.hosting_type
    assert event['metadata']['single_endpoint_mode'] is False
    assert event['metadata']['connect_node']
    assert event['metadata']['nodes']
    assert event['metadata']['connect_node'] in event['metadata']['nodes']
