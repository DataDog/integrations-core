# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from threading import Thread

import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.openmetrics import OpenMetricsCheck

from .common import CHECK_NAME, ENDPOINT

instance_new = {
    'openmetrics_endpoint': 'http://localhost:10249/metrics',
    'namespace': 'openmetrics',
    'metrics': [{'metric1': 'renamed.metric1'}, 'metric2', 'counter1', 'counter2'],
    'collect_histogram_buckets': True,
}

instance_new_strict = {
    'openmetrics_endpoint': 'http://localhost:10249/metrics',
    'namespace': 'openmetrics',
    'metrics': [{'metric1': 'renamed.metric1'}, 'metric2', 'counter1'],
    'collect_histogram_buckets': True,
    'use_latest_spec': True,
}

instance_unavailable = {
    'openmetrics_endpoint': 'http://127.0.0.1:4243/metrics',
    'namespace': 'openmetrics',
    'metrics': [{'metric1': 'renamed.metric1'}, 'metric2', 'counter1'],
    'ignore_connection_errors': True,
}


@pytest.mark.parametrize('poll_mock_fixture', ['prometheus_poll_mock', 'openmetrics_poll_mock'])
def test_openmetrics(aggregator, dd_run_check, request, poll_mock_fixture):
    from datadog_checks.base.checks.openmetrics.v2.scraper import OpenMetricsScraper

    request.getfixturevalue(poll_mock_fixture)

    check = OpenMetricsCheck('openmetrics', {}, [instance_new])
    scraper = OpenMetricsScraper(check, instance_new)
    dd_run_check(check)

    aggregator.assert_metric(
        '{}.renamed.metric1'.format(CHECK_NAME),
        tags=['endpoint:http://localhost:10249/metrics', 'node:host1', 'flavor:test', 'matched_label:foobar'],
        metric_type=aggregator.GAUGE,
    )
    aggregator.assert_metric(
        '{}.metric2'.format(CHECK_NAME),
        tags=['endpoint:http://localhost:10249/metrics', 'timestamp:123', 'node:host2', 'matched_label:foobar'],
        metric_type=aggregator.GAUGE,
    )
    aggregator.assert_metric(
        '{}.counter1.count'.format(CHECK_NAME),
        tags=['endpoint:http://localhost:10249/metrics', 'node:host2'],
        metric_type=aggregator.MONOTONIC_COUNT,
    )
    aggregator.assert_metric(
        '{}.counter2.count'.format(CHECK_NAME),
        tags=['endpoint:http://localhost:10249/metrics', 'node:host2'],
        metric_type=aggregator.MONOTONIC_COUNT,
    )
    aggregator.assert_all_metrics_covered()

    assert check.http.options['headers']['Accept'] == '*/*'
    assert scraper.http.options['headers']['Accept'] == 'text/plain'


@pytest.mark.unit
@pytest.mark.skipif(
    find_spec('datadog_checks.base.utils.httpx2_adapter') is None, reason='Base predates httpx2 support'
)
def test_openmetrics_v2_scrapes_with_httpx2(aggregator: AggregatorStub, dd_run_check: Callable[[AgentCheck], None]):
    from datadog_checks.base.utils.httpx2_adapter import HTTPX2Wrapper

    class MetricsHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; version=0.0.4')
            self.end_headers()
            self.wfile.write(b'# TYPE fixture_temperature gauge\nfixture_temperature 42\n')

    with ThreadingHTTPServer(('127.0.0.1', 0), MetricsHandler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()
        try:
            endpoint = f'http://127.0.0.1:{server.server_port}/metrics'
            instance = {
                'openmetrics_endpoint': endpoint,
                'namespace': 'openmetrics',
                'metrics': ['fixture_temperature'],
                'http_backend': 'httpx2',
                'skip_proxy': True,
            }
            check = OpenMetricsCheck('openmetrics', {}, [instance])
            dd_run_check(check)
            assert isinstance(check.scrapers[endpoint].http, HTTPX2Wrapper)
            aggregator.assert_metric('openmetrics.fixture_temperature', value=42, count=1)
        finally:
            server.shutdown()
            thread.join()


def test_openmetrics_use_latest_spec(aggregator, dd_run_check, fake_http_response, openmetrics_payload, caplog):
    from datadog_checks.base.checks.openmetrics.v2.scraper import OpenMetricsScraper

    # We want to make sure that when `use_latest_spec` is enabled, we use the OpenMetrics parser
    # even when the response's `Content-Type` doesn't declare the appropriate media type.
    fake_http_response(ENDPOINT, openmetrics_payload)

    check = OpenMetricsCheck('openmetrics', {}, [instance_new_strict])
    scraper = OpenMetricsScraper(check, instance_new_strict)
    dd_run_check(check)

    aggregator.assert_metric(
        '{}.renamed.metric1'.format(CHECK_NAME),
        tags=['endpoint:http://localhost:10249/metrics', 'node:host1', 'flavor:test', 'matched_label:foobar'],
        metric_type=aggregator.GAUGE,
    )
    aggregator.assert_metric(
        '{}.metric2'.format(CHECK_NAME),
        tags=['endpoint:http://localhost:10249/metrics', 'timestamp:123', 'node:host2', 'matched_label:foobar'],
        metric_type=aggregator.GAUGE,
    )
    aggregator.assert_metric(
        '{}.counter1.count'.format(CHECK_NAME),
        tags=['endpoint:http://localhost:10249/metrics', 'node:host2'],
        metric_type=aggregator.MONOTONIC_COUNT,
    )
    aggregator.assert_all_metrics_covered()

    assert check.http.options['headers']['Accept'] == '*/*'
    assert caplog.text == ''
    assert scraper.http.options['headers']['Accept'] == (
        'application/openmetrics-text;version=1.0.0,application/openmetrics-text;version=0.0.1'
    )


def test_openmetrics_empty_response(aggregator, dd_run_check, fake_http_response, openmetrics_payload, caplog):
    fake_http_response(ENDPOINT, "")

    check = OpenMetricsCheck('openmetrics', {}, [instance_new])
    dd_run_check(check)

    aggregator.assert_all_metrics_covered()


def test_openmetrics_extra_metrics_without_metrics(aggregator, dd_run_check, fake_http_response, prometheus_payload):
    # The V2 scraper accepts `extra_metrics` alone, although the spec marks `metrics` as required.
    instance = {'openmetrics_endpoint': ENDPOINT, 'namespace': 'openmetrics', 'extra_metrics': ['metric2']}
    fake_http_response(ENDPOINT, prometheus_payload)

    check = OpenMetricsCheck('openmetrics', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('{}.metric2'.format(CHECK_NAME), metric_type=aggregator.GAUGE)
    aggregator.assert_all_metrics_covered()


def test_openmetrics_endpoint_unavailable(aggregator, dd_run_check):
    check = OpenMetricsCheck('openmetrics', {}, [instance_unavailable])
    dd_run_check(check)

    # Collects no metrics without error.
    aggregator.assert_all_metrics_covered()
