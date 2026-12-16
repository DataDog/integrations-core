# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import os
from collections import namedtuple

import pytest

from datadog_checks.kube_apiserver_metrics import KubeAPIServerMetricsCheck

from .common import HERE, METRICS_URL, SLIS_URL, serve_fixture

# Constants
CHECK_NAME = "kube_apiserver"


@pytest.fixture()
def mock_metrics(fake_http_response):
    serve_fixture(fake_http_response, os.path.join(HERE, "fixtures", "metrics_slis_1.27.3.txt"))


def test_check_metrics_slis(aggregator, mock_metrics, instance):
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)
    SLIMetric = namedtuple("SLIMetric", ["name", "value", "tags"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:autoregister-completion"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:etcd"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:log"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:ping"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:poststarthook/aggregator-reload-proxy-client-cert"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:poststarthook/apiservice-discovery-controller"]),
        SLIMetric("slis.kubernetes_healthchecks_total", 1, ["sli_name:autoregister-completion", "status:error"]),
        SLIMetric("slis.kubernetes_healthchecks_total", 4, ["sli_name:autoregister-completion", "status:success"]),
        SLIMetric("slis.kubernetes_healthchecks_total", 5, ["sli_name:etcd", "status:success"]),
        SLIMetric("slis.kubernetes_healthchecks_total", 5, ["sli_name:log", "status:success"]),
        SLIMetric("slis.kubernetes_healthchecks_total", 5, ["sli_name:ping", "status:success"]),
        SLIMetric(
            "slis.kubernetes_healthchecks_total",
            5,
            ["sli_name:poststarthook/aggregator-reload-proxy-client-cert", "status:success"],
        ),
        SLIMetric(
            "slis.kubernetes_healthchecks_total",
            5,
            ["sli_name:poststarthook/apiservice-discovery-controller", "status:success"],
        ),
    ]
    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), value=metric.value, tags=metric.tags)

    aggregator.assert_all_metrics_covered()


def test_check_metrics_slis_transform(aggregator, mock_metrics, instance):
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)

    SLIMetric = namedtuple("SLIMetric", ["name", "count", "tags"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 0, ["name:autoregister-completion"]),
        SLIMetric("slis.kubernetes_healthchecks_total", 0, ["name:autoregister-completion", "status:error"]),
    ]

    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count, tags=metric.tags)


def test_check_metrics_slis_filter_by_type(aggregator, mock_metrics, instance):
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)

    SLIMetric = namedtuple("SLIMetric", ["name", "count", "tags"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 0, ["sli_name:autoregister-completion", "type:readyz"]),
        SLIMetric(
            "slis.kubernetes_healthchecks_total", 0, ["sli_name:autoregister-completion", "status:error", "type:readyz"]
        ),
    ]

    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count, tags=metric.tags)


def test_detect_sli_endpoint(aggregator, mock_metrics, instance):
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)
    SLIMetric = namedtuple("SLIMetric", ["name", "count"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 6),
        SLIMetric("slis.kubernetes_healthchecks_total", 7),
    ]
    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count)
    aggregator.assert_all_metrics_covered()


def test_detect_sli_endpoint_404(aggregator, instance, fake_http_response):
    fake_http_response(SLIS_URL, status_code=404)
    fake_http_response(METRICS_URL)
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)
    SLIMetric = namedtuple("SLIMetric", ["name", "count"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 0),
        SLIMetric("slis.kubernetes_healthchecks_total", 0),
    ]
    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count)


def test_detect_sli_endpoint_403(aggregator, instance, fake_http_response):
    fake_http_response(SLIS_URL, status_code=403)
    fake_http_response(METRICS_URL)
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    c.run_check_initializations()
    c.check(instance)
    SLIMetric = namedtuple("SLIMetric", ["name", "count"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 0),
        SLIMetric("slis.kubernetes_healthchecks_total", 0),
    ]
    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count)


def test_auto_conf_instance_resolved_by_check_initializations(fake_http, mock_metrics):
    """The default auto_conf only sets `possible_prometheus_urls`, which are probed once the provider is known."""
    instance = {'possible_prometheus_urls': [METRICS_URL], 'bearer_token_auth': False}
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    assert fake_http.requests == []

    c.run_check_initializations()

    assert instance['health_url'] == METRICS_URL.replace('/metrics', '/healthz')
    assert instance['slis_available'] is True
