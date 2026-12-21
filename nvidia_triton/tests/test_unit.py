# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json

import pytest

from datadog_checks.base.constants import ServiceCheck
from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.base.utils.http_exceptions import HTTPClientConnectionError
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.nvidia_triton import NvidiaTritonCheck
from datadog_checks.nvidia_triton.check import MODEL_CONFIG_CACHE_TTL

from . import common
from .common import METRICS_MOCK, get_fixture_path

API_URL = f'http://{common.HOST}:8000'


def test_check_metrics_nvidia_triton(dd_run_check, aggregator, instance_metrics, fake_http_response):
    """
    Use static files for the metrics and version tests.
    """

    check = NvidiaTritonCheck('nvidia_triton', {}, [instance_metrics])
    with open(get_fixture_path('metrics/metrics'), 'rb') as f:
        fake_http_response(instance_metrics['openmetrics_endpoint'], f.read())
    dd_run_check(check)

    for metric in METRICS_MOCK:
        aggregator.assert_metric(name=metric)
        aggregator.assert_metric_has_tag(metric, 'test:test')

    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())
    aggregator.assert_service_check('nvidia_triton.openmetrics.health', ServiceCheck.OK)


def test_emits_critical_openemtrics_service_check_when_service_is_down(
    dd_run_check, aggregator, instance_metrics, fake_http_response
):
    """
    If we fail to reach the openmetrics endpoint the openmetrics service check should report as critical
    """
    fake_http_response(instance_metrics['openmetrics_endpoint'], status_code=404)
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance_metrics])
    with pytest.raises(Exception, match="HTTPClientStatusError"):
        dd_run_check(check)

    aggregator.assert_all_metrics_covered()
    aggregator.assert_service_check('nvidia_triton.openmetrics.health', ServiceCheck.CRITICAL)


def test_emits_critical_api_service_check_when_service_is_down(aggregator, instance, fake_http_response):
    """
    If we fail to reach the API endpoint the health service check should report as critical
    """
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    fake_http_response(f'{check.server_info_api}/v2/health/ready', status_code=404)
    check._check_server_health()

    aggregator.assert_service_check('nvidia_triton.health.status', ServiceCheck.CRITICAL)


def test_check_nvidia_triton_metadata(datadog_agent, instance, fake_http_response):
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    with open(get_fixture_path('info/v2')) as f:
        fake_http_response(f'{check.server_info_api}/v2', json_data=json.load(f))

    check.check_id = 'test:123'
    check._submit_version_metadata()
    raw_version = '2.38.0'

    major, minor, patch = raw_version.split('.')
    version_metadata = {
        'version.major': major,
        'version.minor': minor,
        'version.patch': patch,
        'version.raw': raw_version,
        'version.scheme': 'semver',
    }
    datadog_agent.assert_metadata('test:123', version_metadata)


@pytest.mark.parametrize(
    'endpoint, expected',
    [
        ('http://localhost:8002/metrics', 'http://localhost:8000'),
        ('http://10.0.0.5:8002/metrics', 'http://10.0.0.5:8000'),
        ('http://[::1]:8002/metrics', 'http://[::1]:8000'),
        ('http://[2406:da14:8ba:1a22:904b::2]:8002/metrics', 'http://[2406:da14:8ba:1a22:904b::2]:8000'),
        ('http://[fe80::1%25eth0]:8002/metrics', 'http://[fe80::1%25eth0]:8000'),
    ],
)
def test_server_info_api_url(instance, endpoint, expected):
    """
    The server info API URL is derived from the openmetrics endpoint by dropping the path and swapping in the
    server port. Regression test for https://github.com/DataDog/integrations-core/issues/22624, where IPv6 hosts
    lost their brackets and produced an unusable URL that made every check run fail with `InvalidURL`.
    """
    instance['openmetrics_endpoint'] = endpoint
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])

    assert check.server_info_api == expected


def load_topology_fixture(path):
    with open(get_fixture_path(f'topology/v2/{path}')) as f:
        return json.load(f)


ENSEMBLE_CONFIGS = {
    model['name']: load_topology_fixture(f'models/{model["name"]}/config')
    for model in load_topology_fixture('repository/index')
}


def register_topology(fake_http_response, configs, versions=None):
    """Register a Triton server serving the given model configs, along with the metrics and server info."""
    versions = versions or {}
    with open(get_fixture_path('metrics/metrics'), 'rb') as f:
        fake_http_response(common.INSTANCE['openmetrics_endpoint'], f.read())
    fake_http_response(f'{API_URL}/v2', json_data={'version': '2.38.0'})
    fake_http_response(f'{API_URL}/v2/health/ready')
    fake_http_response(
        f'{API_URL}/v2/repository/index',
        method='POST',
        json_data=[{'name': name, 'version': versions.get(name, '1'), 'state': 'READY'} for name in configs],
    )
    for name, config in configs.items():
        fake_http_response(f'{API_URL}/v2/models/{name}/config', json_data=config)


def topology_requests(fake_http):
    return [request.url for request in fake_http.requests if '/repository/' in request.url or '/models/' in request.url]


@pytest.mark.parametrize(
    'configs, expected_roles',
    [
        pytest.param(ENSEMBLE_CONFIGS, common.ENSEMBLE_MODEL_ROLES, id='ensemble'),
        pytest.param(
            {
                'tensorrt_llm_bls': common.BLS_MODEL_CONFIG,
                'preprocessing': ENSEMBLE_CONFIGS['preprocessing'],
                'postprocessing': ENSEMBLE_CONFIGS['postprocessing'],
                'tensorrt_llm': ENSEMBLE_CONFIGS['tensorrt_llm'],
                'identity': ENSEMBLE_CONFIGS['identity'],
            },
            {
                # Not loaded on this server.
                'ensemble': None,
                'preprocessing': 'internal',
                'postprocessing': 'internal',
                'tensorrt_llm': 'internal',
                'identity': 'internal',
            },
            id='tensorrt_llm_bls',
        ),
        pytest.param(
            {'tensorrt_llm': ENSEMBLE_CONFIGS['tensorrt_llm']},
            {
                'ensemble': None,
                'identity': None,
                'preprocessing': None,
                'postprocessing': None,
                'tensorrt_llm': 'entry',
            },
            id='direct tensorrt_llm',
        ),
    ],
)
def test_model_role_tags(dd_run_check, aggregator, instance, fake_http_response, configs, expected_roles):
    register_topology(fake_http_response, configs)
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    dd_run_check(check)

    assert common.get_model_roles(aggregator) == {
        model: {f'triton_model_role:{role}'} if role else set() for model, role in expected_roles.items()
    }


@pytest.mark.parametrize(
    'method, url, outcome',
    [
        pytest.param('POST', '/v2/repository/index', FakeHTTPResponse(status_code=403), id='restricted index'),
        pytest.param('GET', '/v2/models/ensemble/config', FakeHTTPResponse(status_code=400), id='restricted config'),
        pytest.param('POST', '/v2/repository/index', HTTPClientConnectionError('refused'), id='connection error'),
        pytest.param('POST', '/v2/repository/index', FakeHTTPResponse(json_result={'error': 'nope'}), id='bad index'),
        pytest.param('GET', '/v2/models/ensemble/config', FakeHTTPResponse(json_result=[]), id='bad config'),
    ],
)
def test_model_topology_unavailable(
    dd_run_check, aggregator, instance, fake_http, fake_http_response, method, url, outcome
):
    register_topology(fake_http_response, ENSEMBLE_CONFIGS)
    fake_http.register_response(method, f'{API_URL}{url}', outcome)
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    dd_run_check(check)
    requests = topology_requests(fake_http)
    dd_run_check(check)

    # The topology endpoints are not called again within the retry interval.
    assert topology_requests(fake_http) == requests
    assert all(roles == set() for roles in common.get_model_roles(aggregator).values())
    for metric in METRICS_MOCK:
        aggregator.assert_metric(name=metric)


def test_model_roles_kept_on_topology_failure(
    dd_run_check, aggregator, instance, fake_http, fake_http_response, mocker
):
    monotonic = mocker.patch('datadog_checks.nvidia_triton.check.time.monotonic', return_value=1000.0)
    register_topology(fake_http_response, ENSEMBLE_CONFIGS)
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    dd_run_check(check)
    roles = dict(check.model_roles)

    # The model was unloaded between the index and config requests.
    fake_http.register_response('GET', f'{API_URL}/v2/models/tensorrt_llm/config', FakeHTTPResponse(status_code=400))
    monotonic.return_value += MODEL_CONFIG_CACHE_TTL
    aggregator.reset()
    dd_run_check(check)

    assert check.model_roles == roles
    assert common.get_model_roles(aggregator) == {
        model: {f'triton_model_role:{role}'} for model, role in common.ENSEMBLE_MODEL_ROLES.items()
    }


def test_model_configs_fetched_on_new_version(dd_run_check, aggregator, instance, fake_http, fake_http_response):
    register_topology(fake_http_response, ENSEMBLE_CONFIGS)
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    dd_run_check(check)
    dd_run_check(check)

    index_url = f'{API_URL}/v2/repository/index'
    config_urls = [f'{API_URL}/v2/models/{name}/config' for name in ENSEMBLE_CONFIGS]
    assert topology_requests(fake_http) == [index_url, *config_urls, index_url]

    register_topology(fake_http_response, ENSEMBLE_CONFIGS, versions={'tensorrt_llm': '2'})
    fake_http.requests.clear()
    dd_run_check(check)

    assert topology_requests(fake_http) == [index_url, f'{API_URL}/v2/models/tensorrt_llm/config']


def test_model_configs_fetched_again_after_cache_ttl(dd_run_check, aggregator, instance, fake_http_response, mocker):
    # Triton can reload a config without changing the model version, for example to change an ensemble step.
    monotonic = mocker.patch('datadog_checks.nvidia_triton.check.time.monotonic', return_value=1000.0)
    register_topology(fake_http_response, ENSEMBLE_CONFIGS)
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    dd_run_check(check)

    ensemble = json.loads(json.dumps(ENSEMBLE_CONFIGS['ensemble']))
    ensemble['ensemble_scheduling']['step'] = [
        step for step in ensemble['ensemble_scheduling']['step'] if step['model_name'] != 'postprocessing'
    ]
    register_topology(fake_http_response, {**ENSEMBLE_CONFIGS, 'ensemble': ensemble})
    dd_run_check(check)
    assert check.model_roles['postprocessing'] == 'internal'

    monotonic.return_value += MODEL_CONFIG_CACHE_TTL
    dd_run_check(check)
    assert check.model_roles['postprocessing'] == 'entry'


def test_model_config_expiries_are_spread(dd_run_check, instance, fake_http, fake_http_response, mocker):
    monotonic = mocker.patch('datadog_checks.nvidia_triton.check.time.monotonic', return_value=1000.0)
    mocker.patch('datadog_checks.nvidia_triton.check.random.uniform', side_effect=[0.5] + [1] * len(ENSEMBLE_CONFIGS))
    register_topology(fake_http_response, ENSEMBLE_CONFIGS)
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    dd_run_check(check)

    first = next(iter(ENSEMBLE_CONFIGS))
    fake_http.requests.clear()
    monotonic.return_value += MODEL_CONFIG_CACHE_TTL / 2
    dd_run_check(check)

    assert topology_requests(fake_http) == [f'{API_URL}/v2/repository/index', f'{API_URL}/v2/models/{first}/config']


@pytest.mark.parametrize(
    'options',
    [
        pytest.param({'collect_model_topology': False}, id='topology disabled'),
        pytest.param({'collect_server_info': False}, id='server info disabled'),
    ],
)
def test_model_topology_disabled(dd_run_check, aggregator, instance, fake_http, fake_http_response, options):
    instance.update(options)
    register_topology(fake_http_response, ENSEMBLE_CONFIGS)
    check = NvidiaTritonCheck('nvidia_triton', {}, [instance])
    dd_run_check(check)

    assert topology_requests(fake_http) == []
    assert all(roles == set() for roles in common.get_model_roles(aggregator).values())
