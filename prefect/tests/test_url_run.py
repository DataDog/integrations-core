# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import pytest

from datadog_checks.base.utils.http_exceptions import HTTPClientInvalidURLError
from datadog_checks.prefect import PrefectCheck

pytestmark = pytest.mark.unit

API_REQUESTS = [
    ('GET', '/version'),
    ('GET', '/health'),
    ('GET', '/ready'),
    ('POST', '/work_pools/filter'),
    ('POST', '/work_queues/filter'),
    ('POST', '/v2/concurrency_limits/filter'),
    ('POST', '/concurrency_limits/filter'),
    ('POST', '/flows/filter'),
    ('POST', '/deployments/filter'),
    ('POST', '/flow_runs/filter'),
    ('POST', '/task_runs/filter'),
    ('POST', '/events/filter'),
]


def test_rejected_url_fails_run_without_metrics(dd_run_check, aggregator, fake_http):
    # A URL the HTTP client can never send must fail the run, not report Prefect as unhealthy.
    check = PrefectCheck('prefect', {}, [{'prefect_url': 'unix:///'}])

    with pytest.raises(Exception, match='prefect_url'):
        dd_run_check(check)

    assert aggregator.metric_names == []
    assert fake_http.requests == []


def test_url_without_host_reports_api_down(dd_run_check, aggregator, fake_http):
    # Validation must let any other URL reach the HTTP client, whose errors the check reports as the API being down.
    url = 'http:///api'
    for method, endpoint in API_REQUESTS:
        fake_http.register_response(method, f'{url}{endpoint}', HTTPClientInvalidURLError('No host supplied'))
    check = PrefectCheck('prefect', {}, [{'prefect_url': url}])

    dd_run_check(check)

    assert f'{url}/health' in [request.url for request in fake_http.requests]
    aggregator.assert_metric('prefect.server.health', 0)
    aggregator.assert_metric('prefect.server.ready', 0)
