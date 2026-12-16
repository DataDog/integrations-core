# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import os

import pytest

from datadog_checks.kube_scheduler import KubeSchedulerCheck

from .common import HERE

# Constants
CHECK_NAME = 'kube_scheduler'


@pytest.fixture()
def mock_metrics(fake_http_response):
    f_name = os.path.join(HERE, 'fixtures', 'metrics_slis_1.27.3.txt')
    with open(f_name, 'r') as f:
        text_data = f.read()
    fake_http_response('http://localhost:10251/metrics')
    fake_http_response('http://localhost:10251/metrics/slis', text_data, headers={'Content-Type': 'text/plain'})
    fake_http_response('http://localhost:10251/healthz')


def test_check_metrics_slis(aggregator, mock_metrics, instance):
    c = KubeSchedulerCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)

    def assert_metric(name, **kwargs):
        # Wrapper to keep assertions < 120 chars
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, name), **kwargs)

    assert_metric('slis.kubernetes_healthcheck', value=1, tags=['sli_name:ping'])
    assert_metric(
        'slis.kubernetes_healthchecks_total',
        value=2450,
        tags=['sli_name:ping', 'status:success'],
    )

    aggregator.assert_all_metrics_covered()


def test_check_metrics_slis_transform(aggregator, mock_metrics, instance):
    c = KubeSchedulerCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)

    def assert_metric(name, **kwargs):
        # Wrapper to keep assertions < 120 chars
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, name), **kwargs)

    # Check that no metrics with `name` tag come through
    assert_metric('slis.kubernetes_healthcheck', count=0, metric_type=aggregator.GAUGE, tags=['name:attachdetach'])
    assert_metric(
        'slis.kubernetes_healthchecks_total',
        metric_type=aggregator.MONOTONIC_COUNT,
        count=0,
        tags=['name:attachdetach', 'status:success'],
    )


def test_check_metrics_slis_filter_by_type(aggregator, mock_metrics, instance):
    c = KubeSchedulerCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)

    def assert_metric(name, **kwargs):
        # Wrapper to keep assertions < 120 chars
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, name), **kwargs)

    # Check that metrics with type other than `healthz` are filtered out
    assert_metric(
        'slis.kubernetes_healthcheck', count=0, metric_type=aggregator.GAUGE, tags=['sli_name:etcd', 'type:readyz']
    )

    assert_metric(
        'slis.kubernetes_healthchecks_total',
        metric_type=aggregator.MONOTONIC_COUNT,
        count=0,
        tags=['sli_name:etcd', 'status:success', 'type:readyz'],
    )


def test_detect_sli_endpoint(mock_metrics, instance):
    c = KubeSchedulerCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)
    assert c._slis_available is True


def test_detect_sli_endpoint_404(mock_metrics, fake_http_response, instance):
    fake_http_response('http://localhost:10251/metrics/slis', status_code=404)
    c = KubeSchedulerCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)
    assert c._slis_available is False


def test_detect_sli_endpoint_403(mock_metrics, fake_http_response, instance):
    fake_http_response('http://localhost:10251/metrics/slis', status_code=403)
    c = KubeSchedulerCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)
    assert c._slis_available is False


def test_auto_conf_instance_resolved_by_check_initializations(fake_http, mock_metrics):
    """The default auto_conf only sets `possible_prometheus_urls`, which are probed once the provider is known."""
    instance = {'possible_prometheus_urls': ['http://localhost:10251/metrics']}
    c = KubeSchedulerCheck(CHECK_NAME, {}, [instance])
    assert fake_http.requests == []

    c.run_check_initializations()

    assert instance['health_url'] == 'http://localhost:10251/healthz'
    assert c._slis_available is True
