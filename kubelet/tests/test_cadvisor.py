# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import sys

import mock
import pytest

from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.base.utils.http_exceptions import HTTPClientStatusError
from datadog_checks.kubelet import KubeletCheck

from .test_kubelet import EXPECTED_METRICS_COMMON, NODE_SPEC, mock_from_file

# Skip the whole tests module on Windows
pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='tests for linux only')

EXPECTED_METRICS_CADVISOR = ['kubernetes.network_errors', 'kubernetes.diskio.io_service_bytes.stats.total']


@pytest.fixture
def tagger():
    from datadog_checks.base.stubs import tagger

    tagger.reset()
    # We filter out slices unknown by the tagger, mock a non-empty taglist
    tagger.set_default_tags(["foo:bar"])
    return tagger


def test_detect_cadvisor_404(fake_http):
    fake_http.register_response(
        'HEAD', 'http://kubelet:4192/api/v1.3/subcontainers/', FakeHTTPResponse(status_code=404)
    )
    check = KubeletCheck('kubelet', {}, [{}])
    with pytest.raises(HTTPClientStatusError):
        check.detect_cadvisor('http://kubelet:10250', 4192)


def test_detect_cadvisor_port_zero(fake_http):
    check = KubeletCheck('kubelet', {}, [{}])
    with pytest.raises(ValueError, match='cAdvisor port set to 0'):
        check.detect_cadvisor('http://kubelet:10250', 0)
    fake_http.assert_requests([])


def test_legacy_cadvisor_does_not_inherit_agent_proxy(monkeypatch, datadog_agent):
    proxy = {'http': 'http://agent-proxy.invalid:3128'}
    monkeypatch.setitem(datadog_agent._config, 'proxy', proxy)
    check = KubeletCheck('kubelet', {}, [{}])

    assert check.http.options['proxies'] == proxy
    assert check._cadvisor_http.options['proxies'] is None
    assert check._cadvisor_http.trust_env


def test_kubelet_check_cadvisor(monkeypatch, aggregator, tagger, fake_http):
    instance = {'tags': ['instance:tag'], 'cadvisor_port': 4194, 'headers': {'Authorization': 'Bearer kubelet-token'}}
    init_config = {'headers': {'Authorization': 'Bearer init-token'}}
    cadvisor_url = 'http://127.0.0.1:4194/api/v1.3/subcontainers/'
    fake_http.register_response(
        'HEAD', cadvisor_url, FakeHTTPResponse(), match_options={'timeout': 1, 'allow_redirects': False}
    )
    fake_http.register_response(
        'GET',
        cadvisor_url,
        FakeHTTPResponse(json_result=json.loads(mock_from_file('cadvisor_1.2.json'))),
        match_options={'timeout': 10},
    )
    fake_http.register_response('HEAD', 'http://127.0.0.1:10255/metrics/probes', FakeHTTPResponse(status_code=404))
    check = KubeletCheck('kubelet', init_config, [instance])
    # fake_http records client settings but doesn't apply them to requests.
    legacy_client = fake_http.created_clients[0]
    assert not legacy_client.instance
    assert legacy_client.init_config == {'use_agent_proxy': False}
    monkeypatch.setattr(
        check, 'retrieve_pod_list', mock.Mock(return_value=json.loads(mock_from_file('pods_list_1.2.json')))
    )
    mock_resp = mock.Mock(status_code=200, raise_for_status=mock.Mock())
    mock_resp.json = mock.Mock(return_value=NODE_SPEC)
    monkeypatch.setattr(check, '_retrieve_node_spec', mock.Mock(return_value=mock_resp))
    monkeypatch.setattr(
        check, '_retrieve_stats', mock.Mock(return_value=json.loads(mock_from_file('stats_summary.json')))
    )
    monkeypatch.setattr(check, '_perform_kubelet_check', mock.Mock(return_value=None))
    monkeypatch.setattr(check, 'process', mock.Mock(return_value=None))

    # Run twice so rate metrics are emitted.
    check.check(instance)
    check.check(instance)
    for metric in EXPECTED_METRICS_COMMON:
        aggregator.assert_metric(metric)
        aggregator.assert_metric_has_tag(metric, "instance:tag")
    for metric in EXPECTED_METRICS_CADVISOR:
        aggregator.assert_metric(metric)
        aggregator.assert_metric_has_tag(metric, "instance:tag")

    assert aggregator.metrics_asserted_pct == 100.0
