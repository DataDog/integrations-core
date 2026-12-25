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


def test_check_metrics_slis(aggregator, mock_metrics, instance, dd_run_check):
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    dd_run_check(c)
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


def test_check_metrics_slis_transform(aggregator, mock_metrics, instance, dd_run_check):
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    dd_run_check(c)

    SLIMetric = namedtuple("SLIMetric", ["name", "count", "tags"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 0, ["name:autoregister-completion"]),
        SLIMetric("slis.kubernetes_healthchecks_total", 0, ["name:autoregister-completion", "status:error"]),
    ]

    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count, tags=metric.tags)


def test_check_metrics_slis_filter_by_type(aggregator, mock_metrics, instance, dd_run_check):
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    dd_run_check(c)

    SLIMetric = namedtuple("SLIMetric", ["name", "count", "tags"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 0, ["sli_name:autoregister-completion", "type:readyz"]),
        SLIMetric(
            "slis.kubernetes_healthchecks_total", 0, ["sli_name:autoregister-completion", "status:error", "type:readyz"]
        ),
    ]

    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count, tags=metric.tags)


def test_detect_sli_endpoint(aggregator, mock_metrics, instance, dd_run_check):
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    dd_run_check(c)
    SLIMetric = namedtuple("SLIMetric", ["name", "count"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 6),
        SLIMetric("slis.kubernetes_healthchecks_total", 7),
    ]
    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count)
    aggregator.assert_all_metrics_covered()


def test_detect_sli_endpoint_404(aggregator, instance, fake_http_response, dd_run_check):
    fake_http_response(SLIS_URL, status_code=404)
    fake_http_response(METRICS_URL)
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    dd_run_check(c)
    SLIMetric = namedtuple("SLIMetric", ["name", "count"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 0),
        SLIMetric("slis.kubernetes_healthchecks_total", 0),
    ]
    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count)


def test_detect_sli_endpoint_403(aggregator, instance, fake_http_response, dd_run_check):
    fake_http_response(SLIS_URL, status_code=403)
    fake_http_response(METRICS_URL)
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    dd_run_check(c)
    SLIMetric = namedtuple("SLIMetric", ["name", "count"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 0),
        SLIMetric("slis.kubernetes_healthchecks_total", 0),
    ]
    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), count=metric.count)


def test_auto_conf_instance_resolved_on_first_run(mock_metrics, dd_run_check):
    """The default auto_conf only sets `possible_prometheus_urls`, resolved after `__init__` by newer base versions."""
    instance = {'possible_prometheus_urls': [METRICS_URL], 'bearer_token_auth': False}
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])

    dd_run_check(c)

    assert instance['health_url'] == METRICS_URL.replace('/metrics', '/healthz')
    assert instance['slis_available'] is True


def test_check_metrics_slis_custom_types_readyz(aggregator, mock_metrics, instance, dd_run_check):
    instance["sli_metrics_types"] = ["readyz"]
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    dd_run_check(c)
    SLIMetric = namedtuple("SLIMetric", ["name", "value", "tags"])

    expected_metrics = [
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:autoregister-completion", "sli_type:readyz"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:etcd", "sli_type:readyz"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:etcd-readiness", "sli_type:readyz"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:informer-sync", "sli_type:readyz"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:log", "sli_type:readyz"]),
        SLIMetric("slis.kubernetes_healthcheck", 1, ["sli_name:ping", "sli_type:readyz"]),
        SLIMetric(
            "slis.kubernetes_healthcheck",
            1,
            ["sli_name:poststarthook/aggregator-reload-proxy-client-cert", "sli_type:readyz"],
        ),
        SLIMetric(
            "slis.kubernetes_healthcheck",
            1,
            ["sli_name:poststarthook/apiservice-discovery-controller", "sli_type:readyz"],
        ),
        SLIMetric(
            "slis.kubernetes_healthchecks_total",
            2,
            ["sli_name:autoregister-completion", "status:error", "sli_type:readyz"],
        ),
        SLIMetric(
            "slis.kubernetes_healthchecks_total",
            2023,
            ["sli_name:autoregister-completion", "status:success", "sli_type:readyz"],
        ),
        SLIMetric("slis.kubernetes_healthchecks_total", 2025, ["sli_name:etcd", "status:success", "sli_type:readyz"]),
        SLIMetric(
            "slis.kubernetes_healthchecks_total",
            2025,
            ["sli_name:etcd-readiness", "status:success", "sli_type:readyz"],
        ),
        SLIMetric(
            "slis.kubernetes_healthchecks_total",
            2025,
            ["sli_name:informer-sync", "status:success", "sli_type:readyz"],
        ),
        SLIMetric("slis.kubernetes_healthchecks_total", 2025, ["sli_name:log", "status:success", "sli_type:readyz"]),
        SLIMetric("slis.kubernetes_healthchecks_total", 2025, ["sli_name:ping", "status:success", "sli_type:readyz"]),
        SLIMetric(
            "slis.kubernetes_healthchecks_total",
            2025,
            ["sli_name:poststarthook/aggregator-reload-proxy-client-cert", "status:success", "sli_type:readyz"],
        ),
        SLIMetric(
            "slis.kubernetes_healthchecks_total",
            2025,
            ["sli_name:poststarthook/apiservice-discovery-controller", "status:success", "sli_type:readyz"],
        ),
    ]
    for metric in expected_metrics:
        aggregator.assert_metric("{}.{}".format(CHECK_NAME, metric.name), value=metric.value, tags=metric.tags)

    aggregator.assert_all_metrics_covered()


def test_check_metrics_slis_custom_types_multiple(aggregator, mock_metrics, instance, dd_run_check):
    instance["sli_metrics_types"] = ["livez", "readyz"]
    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])
    dd_run_check(c)

    aggregator.assert_metric(
        "{}.slis.kubernetes_healthcheck".format(CHECK_NAME),
        value=1,
        tags=["sli_name:ping", "sli_type:livez"],
    )
    aggregator.assert_metric(
        "{}.slis.kubernetes_healthcheck".format(CHECK_NAME),
        value=1,
        tags=["sli_name:ping", "sli_type:readyz"],
    )
    aggregator.assert_metric(
        "{}.slis.kubernetes_healthcheck".format(CHECK_NAME),
        count=0,
        tags=["sli_name:ping", "sli_type:healthz"],
    )


@pytest.mark.parametrize(
    "initial_failure",
    [
        pytest.param(ConnectionError("connection refused"), id="connection-error"),
        pytest.param(503, id="http-503"),
    ],
)
def test_detect_sli_endpoint_retries_after_transient_error(
    aggregator, instance, fake_http, fake_http_response, dd_run_check, initial_failure
):
    serve_fixture(fake_http_response, os.path.join(HERE, "fixtures", "metrics_slis_1.27.3.txt"))
    if isinstance(initial_failure, Exception):
        fake_http.register_response("GET", SLIS_URL, initial_failure, once=True)
    else:
        fake_http_response(SLIS_URL, status_code=initial_failure, once=True)

    c = KubeAPIServerMetricsCheck(CHECK_NAME, {}, [instance])

    dd_run_check(c)

    assert instance["slis_available"] is None
    aggregator.assert_metric("{}.slis.kubernetes_healthcheck".format(CHECK_NAME), count=0)
    aggregator.assert_metric("{}.slis.kubernetes_healthchecks_total".format(CHECK_NAME), count=0)

    dd_run_check(c)

    assert instance["slis_available"] is True
    fake_http.assert_all_responses_consumed()
    aggregator.assert_metric("{}.slis.kubernetes_healthcheck".format(CHECK_NAME), count=6)
    aggregator.assert_metric("{}.slis.kubernetes_healthchecks_total".format(CHECK_NAME), count=7)
