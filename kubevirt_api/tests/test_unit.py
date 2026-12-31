# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import base64
import json
import subprocess
from copy import deepcopy
from typing import Unpack
from unittest.mock import MagicMock

import pytest

from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils.http_protocol import HTTPRequestOptions, HTTPResponse
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.kubevirt_api import KubeVirtApiCheck

from .conftest import mock_http_responses
from .constants import BAD_METRICS_HOSTNAME_INSTANCE, HEALTHZ_TAGS
from .mock_response import GET_VMIS_RESPONSE, GET_VMS_RESPONSE

pytestmark = [pytest.mark.unit]


def test_check_collects_all_metrics(dd_run_check, aggregator, instance, mocker):
    mocker.patch("requests.Session.get", wraps=mock_http_responses)
    fake_http = FakeHTTPClient()
    mocker.patch('datadog_checks.base.utils.kube_client.create_http_client', return_value=fake_http)
    server = 'http://127.0.0.1:1'
    instance['kube_config_dict'] = {
        'current-context': 'local',
        'contexts': [{'name': 'local', 'context': {'cluster': 'local'}}],
        'clusters': [{'name': 'local', 'cluster': {'server': server}}],
    }
    for resource, response in [('virtualmachines', GET_VMS_RESPONSE), ('virtualmachineinstances', GET_VMIS_RESPONSE)]:
        fake_http.register_response(
            'GET', f'{server}/apis/kubevirt.io/v1/{resource}', FakeHTTPResponse(json_result=response)
        )

    check = KubeVirtApiCheck("kubevirt_api", {}, [instance])
    dd_run_check(check)
    assert [request.url for request in fake_http.requests] == [
        f'{server}/apis/kubevirt.io/v1/virtualmachines',
        f'{server}/apis/kubevirt.io/v1/virtualmachineinstances',
    ]

    aggregator.assert_metric(
        "kubevirt_api.can_connect",
        value=1,
        tags=HEALTHZ_TAGS,
    )

    metrics_tags = [
        "endpoint:https://10.244.0.38:443/metrics",
        "kube_namespace:kubevirt",
        "pod_name:virt-api-98cf864cc-zkgcd",
    ]

    aggregator.assert_metric("kubevirt_api.process.cpu_seconds.count", tags=metrics_tags)
    aggregator.assert_metric("kubevirt_api.process.max_fds", tags=metrics_tags)
    aggregator.assert_metric("kubevirt_api.process.open_fds", tags=metrics_tags)
    aggregator.assert_metric("kubevirt_api.process.resident_memory_bytes", tags=metrics_tags)
    aggregator.assert_metric("kubevirt_api.process.start_time_seconds", tags=metrics_tags)
    aggregator.assert_metric("kubevirt_api.process.virtual_memory_bytes", tags=metrics_tags)
    aggregator.assert_metric("kubevirt_api.process.virtual_memory_max_bytes", tags=metrics_tags)
    aggregator.assert_metric_has_tags("kubevirt_api.promhttp.metric_handler_requests_in_flight", tags=metrics_tags)
    aggregator.assert_metric_has_tags("kubevirt_api.promhttp.metric_handler_requests.count", tags=metrics_tags)
    aggregator.assert_metric_has_tags(
        "kubevirt_api.rest.client_rate_limiter_duration_seconds.bucket", tags=metrics_tags
    )
    aggregator.assert_metric_has_tags("kubevirt_api.rest.client_rate_limiter_duration_seconds.count", tags=metrics_tags)
    aggregator.assert_metric_has_tags("kubevirt_api.rest.client_rate_limiter_duration_seconds.sum", tags=metrics_tags)
    aggregator.assert_metric_has_tags("kubevirt_api.rest.client_request_latency_seconds.bucket", tags=metrics_tags)
    aggregator.assert_metric_has_tags("kubevirt_api.rest.client_request_latency_seconds.count", tags=metrics_tags)
    aggregator.assert_metric_has_tags("kubevirt_api.rest.client_request_latency_seconds.sum", tags=metrics_tags)
    aggregator.assert_metric_has_tags("kubevirt_api.rest.client_requests.count", tags=metrics_tags)

    # VM metrics
    vm_tags = [
        "kube_namespace:default",
        "vm_name:testvm",
        "vm_uid:46bc4e2b-d287-4408-8393-c7accdd73291",
        "vm_size:small",
        "vm_domain:testvm",
    ]
    aggregator.assert_metric(
        "kubevirt_api.vm.count",
        value=1,
        tags=vm_tags,
    )

    # VMI metrics
    vmi_tags = [
        "kube_namespace:default",
        "vmi_domain:testvm",
        "vmi_name:testvm-2",
        "vmi_nodeName:dev-kubevirt-control-plane",
        "vmi_size:small",
        "vmi_uid:f1f3ae4b-f81f-406f-a574-f12e7e3ba4f2",
        "vmi_phase:Running",
    ]
    aggregator.assert_metric(
        "kubevirt_api.vmi.count",
        value=1,
        tags=vmi_tags,
    )

    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())


def test_inline_oidc_keeps_credentials_across_runs(dd_run_check, aggregator, instance, mocker):
    mocker.patch("requests.Session.get", wraps=mock_http_responses)
    http = FakeHTTPClient()
    mocker.patch('datadog_checks.base.utils.kube_client.create_http_client', return_value=http)
    server = 'https://api.example.test'
    issuer = 'https://issuer.example.test'
    token_url = f'{issuer}/token'
    payload = base64.urlsafe_b64encode(json.dumps({'exp': 4070908800}).encode()).rstrip(b'=').decode()
    rotated_id_token = f'e30.{payload}.signature'
    instance['kube_config_dict'] = {
        'current-context': 'local',
        'contexts': [{'name': 'local', 'context': {'cluster': 'local', 'user': 'reader'}}],
        'clusters': [{'name': 'local', 'cluster': {'server': server}}],
        'users': [
            {
                'name': 'reader',
                'user': {
                    'auth-provider': {
                        'name': 'oidc',
                        'config': {
                            'id-token': 'e30.eyJleHAiOjB9.signature',
                            'refresh-token': 'initial',
                            'idp-issuer-url': issuer,
                            'client-id': 'test-client',
                            'client-secret': 'test-secret',
                        },
                    },
                },
            },
        ],
    }
    http.register_response(
        'GET',
        f'{issuer}/.well-known/openid-configuration',
        FakeHTTPResponse(json_result={'issuer': issuer, 'token_endpoint': token_url}),
    )
    http.register_response(
        'POST',
        token_url,
        FakeHTTPResponse(json_result={'id_token': rotated_id_token, 'refresh_token': 'rotated'}),
        once=True,
    )
    http.register_response('POST', token_url, FakeHTTPResponse(status_code=400))
    for resource in ('virtualmachines', 'virtualmachineinstances'):
        http.register_response(
            'GET', f'{server}/apis/kubevirt.io/v1/{resource}', FakeHTTPResponse(json_result={'items': []})
        )

    check = KubeVirtApiCheck('kubevirt_api', {}, [instance])
    for _ in range(2):
        aggregator.reset()
        dd_run_check(check)
        aggregator.assert_metric('kubevirt_api.vm.count', value=0)
        aggregator.assert_metric('kubevirt_api.vmi.count', value=0)
        aggregator.assert_metric('kubevirt_api.process.open_fds')

    assert sum(request.url == token_url for request in http.requests) == 1
    api_requests = [request for request in http.requests if request.url.startswith(server)]
    assert [request.options['headers']['Authorization'] for request in api_requests] == [
        f'Bearer {rotated_id_token}'
    ] * 4


def test_inline_exec_gets_fresh_credentials_each_poll(dd_run_check, aggregator, instance, mocker):
    mocker.patch('requests.Session.get', wraps=mock_http_responses)
    server = 'https://api.example.test'
    version = 'client.authentication.k8s.io/v1'
    instance['kube_config_dict'] = {
        'current-context': 'local',
        'contexts': [{'name': 'local', 'context': {'cluster': 'local', 'user': 'reader'}}],
        'clusters': [{'name': 'local', 'cluster': {'server': server}}],
        'users': [{'name': 'reader', 'user': {'exec': {'command': 'fake', 'apiVersion': version}}}],
    }

    active_token = 'first'

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        result = {'apiVersion': version, 'kind': 'ExecCredential', 'status': {'token': active_token}}
        return subprocess.CompletedProcess(args, 0, json.dumps(result))

    plugin = mocker.patch('datadog_checks.base.utils.kube_client.subprocess.run', side_effect=run)

    class RotatingTokenAPI(FakeHTTPClient):
        def get(self, url: str, **kwargs: Unpack[HTTPRequestOptions]) -> HTTPResponse:
            response = super().get(url, **kwargs)
            headers = kwargs.get('headers') or {}
            if headers.get('Authorization') != f'Bearer {active_token}':
                return FakeHTTPResponse(status_code=401)
            return response

    http = RotatingTokenAPI()
    mocker.patch('datadog_checks.base.utils.kube_client.create_http_client', return_value=http)
    for resource in ('virtualmachines', 'virtualmachineinstances'):
        http.register_response(
            'GET', f'{server}/apis/kubevirt.io/v1/{resource}', FakeHTTPResponse(json_result={'items': []})
        )

    check = KubeVirtApiCheck('kubevirt_api', {}, [instance])
    for token in ('first', 'second'):
        active_token = token
        aggregator.reset()
        dd_run_check(check)
        aggregator.assert_metric('kubevirt_api.vm.count', value=0)
        aggregator.assert_metric('kubevirt_api.vmi.count', value=0)
        aggregator.assert_metric('kubevirt_api.process.open_fds')

    assert plugin.call_count == 2
    assert [request.options['headers']['Authorization'] for request in http.requests] == [
        'Bearer first',
        'Bearer first',
        'Bearer second',
        'Bearer second',
    ]


def test_check_sends_zero_count_for_vms(dd_run_check, aggregator, instance, mocker):
    mocker.patch("requests.Session.get", wraps=mock_http_responses)

    check = KubeVirtApiCheck("kubevirt_api", {}, [instance])

    check._setup_kube_client = lambda: None
    check.kube_client = MagicMock()
    check.kube_client.get_vms.return_value = []
    check.kube_client.get_vmis.return_value = []

    dd_run_check(check)

    aggregator.assert_metric(
        "kubevirt_api.can_connect",
        value=1,
        tags=HEALTHZ_TAGS,
    )

    aggregator.assert_metric("kubevirt_api.vm.count", value=0)


def test_check_sends_zero_count_for_vmis(dd_run_check, aggregator, instance, mocker):
    mocker.patch("requests.Session.get", wraps=mock_http_responses)

    check = KubeVirtApiCheck("kubevirt_api", {}, [instance])

    check._setup_kube_client = lambda: None
    check.kube_client = MagicMock()
    check.kube_client.get_vms.return_value = []
    check.kube_client.get_vmis.return_value = []

    dd_run_check(check)

    aggregator.assert_metric(
        "kubevirt_api.can_connect",
        value=1,
        tags=HEALTHZ_TAGS,
    )

    aggregator.assert_metric("kubevirt_api.vmi.count", value=0)


def test_emits_zero_can_connect_when_service_is_down(dd_run_check, aggregator, instance):
    check = KubeVirtApiCheck("kubevirt_api", {}, [instance])
    check._setup_kube_client = lambda: None
    check.kube_client = MagicMock()
    check.kube_client.get_vms.return_value = []
    check.kube_client.get_vmis.return_value = []

    with pytest.raises(Exception):
        dd_run_check(check)

    aggregator.assert_metric(
        "kubevirt_api.can_connect",
        value=0,
        tags=HEALTHZ_TAGS,
    )


def test_emits_one_can_connect_when_service_is_up(dd_run_check, aggregator, instance, mocker):
    mocker.patch("requests.Session.get", wraps=mock_http_responses)

    check = KubeVirtApiCheck("kubevirt_api", {}, [instance])
    check._setup_kube_client = lambda: None
    check.kube_client = MagicMock()
    check.kube_client.get_vms.return_value = GET_VMS_RESPONSE["items"]
    check.kube_client.get_vmis.return_value = GET_VMIS_RESPONSE["items"]

    dd_run_check(check)
    aggregator.assert_metric(
        "kubevirt_api.can_connect",
        value=1,
        tags=HEALTHZ_TAGS,
    )


def test_raise_exception_when_metrics_endpoint_is_bad(dd_run_check, aggregator, instance, mocker):
    mocker.patch("requests.Session.get", wraps=mock_http_responses)

    check = KubeVirtApiCheck("kubevirt_api", {}, [BAD_METRICS_HOSTNAME_INSTANCE])
    check._setup_kube_client = lambda: None
    check.kube_client = MagicMock()
    check.kube_client.get_vms.return_value = GET_VMS_RESPONSE["items"]
    check.kube_client.get_vmis.return_value = GET_VMIS_RESPONSE["items"]

    with pytest.raises(Exception):
        dd_run_check(check)

    aggregator.assert_metric(
        "kubevirt_api.can_connect",
        value=1,
        tags=HEALTHZ_TAGS,
    )


def test_raise_exception_cannot_connect_to_kubernetes_api(dd_run_check, aggregator, instance, mocker, caplog):
    mocker.patch("requests.Session.get", wraps=mock_http_responses)

    check = KubeVirtApiCheck("kubevirt_api", {}, [instance])
    with pytest.raises(
        Exception,
    ):
        dd_run_check(check)

    assert "Cannot connect to Kubernetes API:" in caplog.text


def test_log_warning_healthz_endpoint_not_provided(dd_run_check, aggregator, instance, mocker, caplog):
    mocker.patch("requests.Session.get", wraps=mock_http_responses)

    new_instance = deepcopy(instance)
    new_instance.pop("kubevirt_api_healthz_endpoint")

    check = KubeVirtApiCheck("kubevirt_api", {}, [new_instance])

    check._setup_kube_client = lambda: None
    check.kube_client = MagicMock()
    check.kube_client.get_vms.return_value = GET_VMS_RESPONSE["items"]
    check.kube_client.get_vmis.return_value = GET_VMIS_RESPONSE["items"]

    dd_run_check(check)

    assert (
        "Skipping health check. Please provide a `kubevirt_api_healthz_endpoint` to ensure the health of the KubeVirt API."  # noqa: E501
        in caplog.text
    )
