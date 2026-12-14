# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

# stdlib
import os

import mock
import pytest

# project
from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.http_exceptions import HTTPClientStatusError
from datadog_checks.kube_dns import KubeDNSCheck

customtag = "custom:tag"

instance = {'prometheus_endpoint': 'http://localhost:10055/metrics', 'tags': [customtag]}
HEALTH_URL = 'http://localhost:8081/readiness'


@pytest.fixture()
def mock_get(fake_http_response):
    f_name = os.path.join(os.path.dirname(__file__), 'fixtures', 'metrics.txt')
    with open(f_name, 'r') as f:
        text_data = f.read()
    fake_http_response('http://localhost:10055/metrics', text_data, headers={'Content-Type': 'text/plain'})
    fake_http_response(HEALTH_URL)


@pytest.fixture
def aggregator():
    from datadog_checks.base.stubs import aggregator

    aggregator.reset()
    return aggregator


class TestKubeDNS:
    """Basic Test for kube_dns integration."""

    CHECK_NAME = 'kube_dns'
    NAMESPACE = 'kubedns'
    METRICS = [
        NAMESPACE + '.response_size.bytes.count',
        NAMESPACE + '.response_size.bytes.sum',
        NAMESPACE + '.request_duration.seconds.count',
        NAMESPACE + '.request_duration.seconds.sum',
        NAMESPACE + '.request_count',
        NAMESPACE + '.error_count',
        NAMESPACE + '.cachemiss_count',
    ]
    COUNT_METRICS = [
        NAMESPACE + '.request_count.count',
        NAMESPACE + '.error_count.count',
        NAMESPACE + '.cachemiss_count.count',
    ]

    def test_check(self, aggregator, mock_get):
        """
        Testing kube_dns check.
        """

        check = KubeDNSCheck('kube_dns', {}, [instance])
        check.check(instance)

        # check that we then get the count metrics also
        check.check(instance)
        for metric in self.METRICS + self.COUNT_METRICS:
            aggregator.assert_metric(metric)
            aggregator.assert_metric_has_tag(metric, customtag)

        aggregator.assert_all_metrics_covered()

        # Make sure instance tags are not modified, see #3066
        aggregator.reset()
        check.check(instance)
        name = self.NAMESPACE + ".request_duration.seconds.sum"
        aggregator.assert_metric(name)
        aggregator.assert_metric(name, tags=['custom:tag', 'system:reverse'])

    def test_service_check_ok(self, monkeypatch, fake_http_response):
        instance_tags = [customtag]

        check = KubeDNSCheck(self.CHECK_NAME, {}, [instance])

        monkeypatch.setattr(check, 'service_check', mock.Mock())

        calls = [
            mock.call(self.NAMESPACE + '.up', AgentCheck.OK, tags=instance_tags),
            mock.call(self.NAMESPACE + '.up', AgentCheck.CRITICAL, tags=instance_tags, message='health check failed'),
        ]

        # successful health check
        fake_http_response(HEALTH_URL, once=True)
        check._perform_service_check(instance)

        # failed health check
        fake_http_response(
            HEALTH_URL, status_code=500, status_error=HTTPClientStatusError('health check failed'), once=True
        )
        check._perform_service_check(instance)

        check.service_check.assert_has_calls(calls)
