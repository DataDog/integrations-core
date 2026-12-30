# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
import ssl
from collections.abc import Callable
from pathlib import Path
from shutil import copyfile
from typing import Any
from urllib.parse import urlsplit

import certifi
import pytest
import yaml
from keystoneauth1.adapter import Adapter
from keystoneauth1.session import Session as KeystoneSession
from openstack.config import loader
from pytest_mock import MockerFixture
from requests import PreparedRequest, Response, Session
from requests.exceptions import SSLError

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils import http as base_http
from datadog_checks.base.utils.http_exceptions import (
    HTTPClientConnectionError,
    HTTPClientSSLError,
    HTTPClientStatusError,
    HTTPClientTimeoutError,
)
from datadog_checks.base.utils.http_protocol import HTTPHeaders
from datadog_checks.openstack_controller import OpenStackControllerCheck
from datadog_checks.openstack_controller.legacy.openstack_controller_legacy import OpenStackControllerLegacyCheck

pytestmark = pytest.mark.unit

KEYSTONE = 'https://identity.example.test/v3'
NEUTRON = 'https://network.example.test/proxy/v2.0'
NOVA = 'https://compute.example.test/proxy/v2.1/scope'
PROJECT = {'id': 'monitored', 'name': 'workload'}


@pytest.fixture
def named_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> Callable[..., OpenStackControllerLegacyCheck]:
    def configure(
        *,
        auth_method: str = 'password',
        override: bool = False,
        max_microversion: str = '2.96',
        retry_config: dict[str, Any] | None = None,
    ) -> OpenStackControllerLegacyCheck:
        ca, cert, key = (tmp_path / name for name in ('ca.pem', 'client.pem', 'client-key.pem'))
        for path in (ca, cert, key):
            path.touch()
        if auth_method == 'password':
            auth = {
                'username': 'monitor-user',
                'user_domain_name': 'Default',
                'project_id': 'scope',
                'password': 'clouds-password',
            }
            secure_auth = {'password': 'fixture-password'}
            expected_identity = {
                'user': {'name': 'monitor-user', 'domain': {'name': 'Default'}, 'password': 'fixture-password'}
            }
        else:
            auth = {'application_credential_id': 'fixture-id', 'application_credential_secret': 'clouds-secret'}
            secure_auth = {'application_credential_secret': 'fixture-secret'}
            expected_identity = {'id': 'fixture-id', 'secret': 'fixture-secret'}

        cloud = {
            'auth_type': f'v3{auth_method.replace("_", "")}',
            'auth': {'auth_url': KEYSTONE, **auth},
            'region_name': 'RegionTwo',
            'interface': 'internal',
            'cacert': str(ca),
            'cert': str(cert),
            'key': str(key),
            'api_timeout': 4.5,
            **(retry_config or {}),
        }
        if override:
            cloud.update(
                compute_endpoint_override=NOVA.removesuffix('/scope') + '/%(project_id)s',
                network_endpoint_override=NEUTRON.replace('/proxy/', '/%(user_id)s/'),
                network_api_version='2',
            )
        decoy = {**cloud, 'auth': {'auth_url': 'https://other-identity.example.test/v3', **auth}}
        clouds = tmp_path / 'clouds.yaml'
        clouds.write_text(
            yaml.safe_dump({'clouds': {'decoy': decoy, 'monitor': cloud}}, sort_keys=False), encoding='utf-8'
        )
        secure = tmp_path / 'secure.yaml'
        secure.write_text(yaml.safe_dump({'clouds': {'monitor': {'auth': secure_auth}}}), encoding='utf-8')
        default_clouds = tmp_path / 'default-clouds.yaml'
        default_clouds.write_text('clouds: {}\n', encoding='utf-8')
        monkeypatch.setenv('OS_CLIENT_CONFIG_FILE', str(default_clouds))
        monkeypatch.setenv('OS_CLIENT_SECURE_FILE', str(secure))
        monkeypatch.delenv('OS_CLOUD', raising=False)
        monkeypatch.setattr(loader, 'SECURE_FILES', [str(secure)])
        monkeypatch.setattr(loader, 'VENDOR_FILES', [])

        catalog = []
        for service, name, endpoint in [('compute', 'nova', NOVA), ('network', 'neutron', NEUTRON)]:
            catalog_endpoint = endpoint.replace('.example.test', '-catalog.example.test') if override else endpoint
            catalog.append(
                {
                    'type': service,
                    'name': name,
                    'id': name,
                    'endpoints': [
                        {'id': label, 'region': region, 'interface': interface, 'url': url}
                        for label, region, interface, url in [
                            ('wrong-region-first', 'RegionOne', 'internal', 'https://region-one.example.test'),
                            ('wrong-interface-first', 'RegionTwo', 'public', 'https://public.example.test'),
                            ('selected', 'RegionTwo', 'internal', catalog_endpoint),
                            ('wrong-interface-last', 'RegionTwo', 'admin', 'https://admin.example.test'),
                            ('wrong-region-last', 'RegionThree', 'internal', 'https://region-three.example.test'),
                        ]
                    ],
                }
            )
        catalog.append(
            {
                'type': 'identity',
                'name': 'keystone',
                'id': 'keystone',
                'endpoints': [{'id': 'identity', 'region': 'RegionTwo', 'interface': 'internal', 'url': KEYSTONE}],
            }
        )
        # Nova can advertise a projectless API URL for a catalog URL scoped to a project.
        nova_version = NOVA.rsplit('/', 1)[0]
        discovery = {
            KEYSTONE: {'id': 'v3.14', 'status': 'stable', 'links': [{'rel': 'self', 'href': KEYSTONE}]},
            NEUTRON: {'id': 'v2.0', 'status': 'CURRENT', 'links': [{'rel': 'self', 'href': NEUTRON}]},
            nova_version: {
                'id': 'v2.1',
                'status': 'CURRENT',
                'min_version': '2.1',
                'version': max_microversion,
                'links': [{'rel': 'self', 'href': nova_version}],
            },
        }
        auth_count = 0

        # The SDK still uses Requests for auth, version discovery and Keystone resource lookups.
        def send(_session: Session, request: PreparedRequest, **options: Any) -> Response:
            nonlocal auth_count
            assert request.url is not None
            url = urlsplit(request.url)
            endpoint = f'{url.scheme}://{url.netloc}{url.path.rstrip("/")}'
            response = Response()
            response.request = request
            response.url = request.url
            response.status_code = 200
            response.headers['Content-Type'] = 'application/json'
            assert (options['verify'], options['cert'], options['timeout']) == (str(ca), (str(cert), str(key)), 4.5)
            if request.method == 'POST' and endpoint == f'{KEYSTONE}/auth/tokens':
                auth_count += 1
                expected_auth = {'identity': {'methods': [auth_method], auth_method: expected_identity}}
                if auth_method == 'password':
                    expected_auth['scope'] = {'project': {'id': 'scope'}}
                assert json.loads(request.body)['auth'] == expected_auth
                response.status_code = 201
                response.headers['X-Subject-Token'] = f'fixture-token-{auth_count}'
                payload = {
                    'token': {
                        'methods': [auth_method],
                        'expires_at': '2099-01-01T00:00:00Z',
                        'project': {'id': 'scope'},
                        'user': {'id': 'proxy'},
                        'catalog': catalog,
                    }
                }
            elif override and '%25(' in url.path:
                # SDK discovery can probe the configured template before substituting its scope for data requests.
                service = nova_version if url.netloc == 'compute.example.test' else NEUTRON
                payload = {
                    'version': {
                        **discovery[service],
                        'links': [{'rel': 'self', 'href': endpoint.replace('%25(', '%(')}],
                    }
                }
            elif endpoint in discovery or endpoint == NOVA:
                payload = {'version': discovery[nova_version if endpoint == NOVA else endpoint]}
            elif endpoint in (
                KEYSTONE.removesuffix('/v3'),
                NEUTRON.removesuffix('/v2.0'),
                nova_version.rsplit('/', 1)[0],
            ):
                version_url = next(service for service in discovery if service.startswith(f'{endpoint}/'))
                payload = {'versions': [discovery[version_url]]}
            elif endpoint == f'{KEYSTONE}/projects':
                assert request.headers['X-Auth-Token'] == f'fixture-token-{auth_count}'
                payload = {'projects': [PROJECT]}
            elif endpoint == f'{KEYSTONE}/projects/{PROJECT["id"]}':
                assert request.headers['X-Auth-Token'] == f'fixture-token-{auth_count}'
                payload = {'project': PROJECT}
            elif endpoint in (f'{KEYSTONE}/services/nova', f'{KEYSTONE}/services/neutron'):
                name = url.path.rsplit('/', 1)[-1]
                payload = {
                    'service': {'id': name, 'name': name, 'type': {'nova': 'compute', 'neutron': 'network'}[name]}
                }
            elif endpoint == f'{KEYSTONE}/endpoints':
                payload = {
                    'endpoints': [
                        {
                            'id': f'{name}-endpoint',
                            'service_id': name,
                            'interface': 'public',
                            'links': {'self': f'{KEYSTONE}/endpoints/{name}-endpoint'},
                        }
                        for name in ('nova', 'neutron')
                    ]
                }
            else:
                pytest.fail(f'Unexpected SDK request: {request.method} {endpoint}')
            response._content = json.dumps(payload).encode()
            return response

        mocker.patch.object(Session, 'send', autospec=True, side_effect=send)
        instance = {
            'name': 'monitoring-check',
            'openstack_cloud_name': 'monitor',
            'openstack_config_file_path': str(clouds),
            'tags': ['team:fixture'],
        }
        return OpenStackControllerCheck('openstack_controller', {}, [instance])

    return configure


@pytest.mark.parametrize(
    ('auth_method', 'override'), [('password', False), ('application_credential', False), ('password', True)]
)
def test_named_cloud_authenticates_and_collects_both_network_pages(
    named_cloud: Callable[..., OpenStackControllerLegacyCheck],
    fake_http: FakeHTTPClient,
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mocker: MockerFixture,
    tmp_path: Path,
    auth_method: str,
    override: bool,
):
    """Both network checks would be lost if endpoint selection, TLS or token retry broke the paginated run."""
    check = named_cloud(auth_method=auth_method, override=override)
    check.instance['collect_project_metrics'] = False
    mocker.patch.object(check, 'populate_servers_cache', return_value={})
    mocker.patch.object(check, 'collect_hypervisors_metrics')
    for network_id, is_up in [('network-one', True), ('network-two', False)]:
        first_page = network_id == 'network-one'
        next_link = 'https://public.example.test/v2.0/networks?limit=1&marker=network-one'
        if not first_page:
            fake_http.register_response('GET', f'{NEUTRON}/networks', FakeHTTPResponse(status_code=401), once=True)
        fake_http.register_response(
            'GET',
            f'{NEUTRON}/networks',
            FakeHTTPResponse(
                json_result={
                    'networks': [
                        {
                            'id': network_id,
                            'name': 'fixture',
                            'admin_state_up': is_up,
                            'tenant_id' if first_page else 'project_id': PROJECT['id'],
                        }
                    ],
                    'networks_links': [{'rel': 'next', 'href': next_link}] if first_page else [],
                }
            ),
            once=True,
        )

    dd_run_check(check)

    fake_http.assert_all_responses_consumed()
    assert len(fake_http.requests) == 3
    assert [req.options.get('params') or {} for req in fake_http.requests] == [
        {},
        {'limit': ['1'], 'marker': ['network-one']},
        {'limit': ['1'], 'marker': ['network-one']},
    ]
    assert [req.options['extra_headers']['X-Auth-Token'] for req in fake_http.requests] == [
        'fixture-token-1',
        'fixture-token-1',
        'fixture-token-2',
    ]
    for req in fake_http.requests:
        assert req.options['verify'] == str(tmp_path / 'ca.pem')
        assert req.options['cert'] == (str(tmp_path / 'client.pem'), str(tmp_path / 'client-key.pem'))
        assert req.options['timeout'] == 4.5
    for service in ('keystone', 'nova', 'neutron'):
        aggregator.assert_service_check(
            f'openstack.{service}.api.up',
            status=check.OK,
            tags=[f'keystone_server: {KEYSTONE}', 'team:fixture'],
            count=1,
        )
    for network_id, status in [('network-one', check.OK), ('network-two', check.CRITICAL)]:
        aggregator.assert_service_check(
            'openstack.neutron.network.up',
            status=status,
            tags=[f'network:{network_id}', 'network_name:fixture', 'tenant_id:monitored', 'team:fixture'],
            count=1,
        )


def test_named_cloud_retries_transient_nova_statuses(
    named_cloud: Callable[..., OpenStackControllerLegacyCheck], fake_http: FakeHTTPClient, mocker: MockerFixture
):
    """Transient Nova responses and a token renewal should not exhaust each other's retry budgets."""
    sleep = mocker.patch('datadog_checks.openstack_controller.legacy.api.sleep')
    check = named_cloud(retry_config={'status_code_retries': 0, 'compute_status_code_retries': 3})
    check.init_api(check.instance, KEYSTONE, [])
    url = f'{NOVA}/servers/detail'
    payload = [{'id': 'vm'}]
    for response in (
        FakeHTTPResponse(status_code=503),
        FakeHTTPResponse(status_code=401),
        FakeHTTPResponse(status_code=429, headers={'Retry-After': '2'}),
        FakeHTTPResponse(status_code=503, headers={'Retry-After': 'unknown'}),
        FakeHTTPResponse(json_result={'servers': payload}),
    ):
        fake_http.register_response('GET', url, response, once=True)

    assert check.get_servers_detail({'status': 'ACTIVE'}) == payload
    assert sleep.call_args_list == [mocker.call(0.5), mocker.call(2), mocker.call(1.0)]
    assert [r.options['params'] for r in fake_http.requests] == [{'all_tenants': True, 'status': 'ACTIVE'}] * 5
    assert [r.options['extra_headers']['X-Auth-Token'] for r in fake_http.requests] == [
        'fixture-token-1',
        'fixture-token-1',
        'fixture-token-2',
        'fixture-token-2',
        'fixture-token-2',
    ]
    fake_http.assert_all_responses_consumed()


def test_named_cloud_retries_neutron_connection_failures(
    named_cloud: Callable[..., OpenStackControllerLegacyCheck], fake_http: FakeHTTPClient, mocker: MockerFixture
):
    """Honor the service's connection retry count and delay, even when the cloud-wide count is zero."""
    sleep = mocker.patch('datadog_checks.openstack_controller.legacy.api.sleep')
    check = named_cloud(
        retry_config={'connect_retries': 0, 'network_connect_retries': 2, 'network_connect_retry_delay': 1.25}
    )
    check.init_api(check.instance, KEYSTONE, [])
    url = f'{NEUTRON}/networks'
    payload = [{'id': 'network'}]
    for outcome in (
        HTTPClientConnectionError('fixture connection failure'),
        HTTPClientTimeoutError('fixture timeout'),
        FakeHTTPResponse(json_result={'networks': payload}),
    ):
        fake_http.register_response('GET', url, outcome, once=True)

    assert check.get_networks() == payload
    assert sleep.call_args_list == [mocker.call(1.25), mocker.call(1.25)]
    assert [r.url for r in fake_http.requests] == [url] * 3
    fake_http.assert_all_responses_consumed()


@pytest.mark.parametrize(
    ('retry_config', 'failure', 'error_type', 'delays'),
    [
        pytest.param({}, FakeHTTPResponse(status_code=503), HTTPClientStatusError, [], id='unset'),
        pytest.param(
            {'network_status_code_retries': 0}, FakeHTTPResponse(status_code=503), HTTPClientStatusError, [], id='zero'
        ),
        pytest.param(
            {'network_status_code_retries': 1},
            FakeHTTPResponse(status_code=503),
            HTTPClientStatusError,
            [0.5],
            id='status-exhausted',
        ),
        pytest.param(
            {'network_connect_retries': 1},
            HTTPClientConnectionError('fixture'),
            HTTPClientConnectionError,
            [0.5],
            id='connection-exhausted',
        ),
        pytest.param(
            {'network_connect_retries': 2}, HTTPClientSSLError('fixture'), HTTPClientSSLError, [], id='tls-error'
        ),
    ],
)
def test_named_cloud_data_retries_are_bounded(
    named_cloud: Callable[..., OpenStackControllerLegacyCheck],
    fake_http: FakeHTTPClient,
    mocker: MockerFixture,
    retry_config: dict[str, Any],
    failure: FakeHTTPResponse | Exception,
    error_type: type[Exception],
    delays: list[float],
):
    """Do not retry beyond the configured budget or retry TLS failures as connection failures."""
    sleep = mocker.patch('datadog_checks.openstack_controller.legacy.api.sleep')
    check = named_cloud(retry_config=retry_config)
    check.init_api(check.instance, KEYSTONE, [])
    url = f'{NEUTRON}/networks'
    fake_http.register_response('GET', url, failure)

    with pytest.raises(error_type):
        check.get_networks()
    assert sleep.call_args_list == [mocker.call(delay) for delay in delays]
    assert [r.url for r in fake_http.requests] == [url] * (len(delays) + 1)


@pytest.mark.parametrize(
    ('status', 'location', 'expected_path'),
    [
        (302, 'networks-new?limit=1', '/networks-new?limit=1'),
        (308, f'{NEUTRON.replace(".test/", ".test:443/")}/networks-new', '/networks-new'),
        (304, 'networks-new', None),
        (302, None, None),
        (302, 'https://another-network.example.test/networks', None),
        (302, f'{NEUTRON.replace("https:", "http:")}/networks', None),
    ],
)
def test_named_cloud_controls_data_redirects(
    named_cloud: Callable[..., OpenStackControllerLegacyCheck],
    fake_http: FakeHTTPClient,
    status: int,
    location: str | None,
    expected_path: str | None,
):
    """Only supported redirects on the configured data origin should result in another authenticated GET."""
    check = named_cloud()
    check.init_api(check.instance, KEYSTONE, [])
    first_url = f'{NEUTRON}/networks'
    fake_http.register_response(
        'GET', first_url, FakeHTTPResponse(status_code=status, headers={'Location': location} if location else {})
    )
    expected_urls = [first_url]
    if expected_path is None:
        with pytest.raises(HTTPClientStatusError) as error:
            check.get_networks()
        assert error.value.response.status_code == status
    else:
        expected_urls.append(f'{NEUTRON}{expected_path}')
        payload = [{'id': 'redirected-network'}]
        fake_http.register_response('GET', expected_urls[-1], FakeHTTPResponse(json_result={'networks': payload}))
        assert check.get_networks() == payload
    assert [request.url for request in fake_http.requests] == expected_urls
    for request in fake_http.requests:
        assert request.options['allow_redirects'] is False
        assert request.options['extra_headers']['X-Auth-Token'] == 'fixture-token-1'


def test_named_cloud_bounds_redirect_chain(
    named_cloud: Callable[..., OpenStackControllerLegacyCheck], fake_http: FakeHTTPClient
):
    """A service redirect loop must not stall collection indefinitely."""
    check = named_cloud()
    check.init_api(check.instance, KEYSTONE, [])
    url = f'{NEUTRON}/networks'
    fake_http.register_response('GET', url, FakeHTTPResponse(status_code=307, headers={'Location': url}))

    with pytest.raises(HTTPClientStatusError):
        check.get_networks()
    assert len(fake_http.requests) == 31


def test_named_cloud_surfaces_tls_error_without_issuer_recovery(mocker: MockerFixture):
    """A failed data request must not open a separate connection to look for issuer certificates."""
    session = KeystoneSession()
    mocker.patch.object(session, 'get_auth_headers', return_value={'X-Auth-Token': 'fixture-scope'})
    connection = mocker.patch('datadog_checks.openstack_controller.legacy.api.connection.Connection')
    connection.return_value.network = Adapter(session, service_type='network', endpoint_override=NEUTRON)
    recover = mocker.patch.object(base_http.RequestsWrapper, 'fetch_intermediate_certs', return_value=[])

    def fail_send(_session: Session, request: PreparedRequest, **_options: Any) -> Response:
        assert request.url == f'{NEUTRON}/networks'
        raise SSLError('fixture certificate verification failed')

    send = mocker.patch.object(Session, 'send', autospec=True, side_effect=fail_send)
    check = OpenStackControllerLegacyCheck('openstack_controller', {}, [{'openstack_cloud_name': 'monitor'}])
    check.init_api(check.instance, KEYSTONE, [])

    with pytest.raises(HTTPClientSSLError, match='fixture certificate verification failed'):
        check.get_networks()

    recover.assert_not_called()
    send.assert_called_once()


@pytest.mark.parametrize(
    ('verify', 'requests_bundle', 'expected_bundle'),
    [
        (True, True, 'requests'),
        (True, False, 'curl'),
        ('explicit', True, 'explicit'),
        (False, True, None),
    ],
)
def test_named_cloud_applies_ca_precedence_to_real_shared_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
    verify: bool | str,
    requests_bundle: bool,
    expected_bundle: str | None,
):
    """The shared client's request context must use the cloud's effective CA and client certificate settings."""
    bundles = {}
    for name in ('explicit', 'requests', 'curl'):
        path = tmp_path / f'{name}.pem'
        copyfile(certifi.where(), path)
        bundles[name] = str(path)
    monkeypatch.setenv('CURL_CA_BUNDLE', bundles['curl'])
    if requests_bundle:
        monkeypatch.setenv('REQUESTS_CA_BUNDLE', bundles['requests'])
    else:
        monkeypatch.delenv('REQUESTS_CA_BUNDLE', raising=False)

    client_files = (str(tmp_path / 'client.pem'), str(tmp_path / 'client-key.pem'))
    session = KeystoneSession(verify=bundles[verify] if isinstance(verify, str) else verify, cert=client_files)
    mocker.patch.object(session, 'get_auth_headers', return_value={'X-Auth-Token': 'fixture-scope'})
    connection = mocker.patch('datadog_checks.openstack_controller.legacy.api.connection.Connection')
    connection.return_value.network = Adapter(session, service_type='network', endpoint_override=NEUTRON)
    load_cas = ssl.SSLContext.load_verify_locations
    loaded_bundles: dict[ssl.SSLContext, str] = {}
    loaded_certificates: dict[ssl.SSLContext, tuple[str, str | None]] = {}

    def load_bundle(
        context: ssl.SSLContext, cafile: str | None = None, capath: str | None = None, cadata: str | bytes | None = None
    ) -> None:
        if cafile is not None:
            loaded_bundles[context] = cafile
        load_cas(context, cafile, capath, cadata)

    def load_certificate(
        context: ssl.SSLContext, certfile: str, keyfile: str | None = None, password: Any = None
    ) -> None:
        loaded_certificates[context] = (certfile, keyfile)

    monkeypatch.setattr(ssl.SSLContext, 'load_verify_locations', load_bundle)
    monkeypatch.setattr(ssl.SSLContext, 'load_cert_chain', load_certificate)

    def send(http_session: Session, request: PreparedRequest, **_options: Any) -> Response:
        assert request.url == f'{NEUTRON}/networks'
        context = http_session.get_adapter(request.url).ssl_context
        if expected_bundle is None:
            assert context.verify_mode == ssl.CERT_NONE
        else:
            assert context.verify_mode == ssl.CERT_REQUIRED
            assert loaded_bundles.get(context) == bundles[expected_bundle]
        assert loaded_certificates.get(context) == client_files
        response = Response()
        response.request = request
        response.url = request.url
        response.status_code = 200
        response._content = b'{"networks": [{"id": "trusted-network"}]}'
        return response

    mocker.patch.object(Session, 'send', autospec=True, side_effect=send)
    check = OpenStackControllerLegacyCheck('openstack_controller', {}, [{'openstack_cloud_name': 'monitor'}])
    check.init_api(check.instance, KEYSTONE, [])

    assert check.get_networks() == [{'id': 'trusted-network'}]


@pytest.mark.parametrize(('environment_proxy', 'bypass'), [(False, False), (True, False), (True, True)])
def test_named_cloud_data_uses_environment_proxy_not_agent_proxy(
    monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture, environment_proxy: bool, bypass: bool
):
    """Private cloud data should use the same environment proxy and bypass settings as SDK auth and discovery."""
    for variable in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY'):
        monkeypatch.delenv(variable, raising=False)
        monkeypatch.delenv(variable.lower(), raising=False)
    proxy = 'http://environment-proxy.example.test:3128'
    if environment_proxy:
        monkeypatch.setenv('HTTP_PROXY', proxy)
    monkeypatch.setenv('NO_PROXY', 'network.example.test' if bypass else 'unrelated.example.test')
    agent_config = base_http.datadog_agent.get_config

    def get_config(name: str) -> Any:
        return {'http': 'http://agent-proxy.example.test:3128'} if name == 'proxy' else agent_config(name)

    mocker.patch.object(base_http.datadog_agent, 'get_config', side_effect=get_config)
    network_url = NEUTRON.replace('https:', 'http:')
    session = KeystoneSession()
    mocker.patch.object(session, 'get_auth_headers', return_value={'X-Auth-Token': 'fixture-scope'})
    connection = mocker.patch('datadog_checks.openstack_controller.legacy.api.connection.Connection')
    connection.return_value.network = Adapter(session, service_type='network', endpoint_override=network_url)

    def send(_session: Session, request: PreparedRequest, **options: Any) -> Response:
        assert request.url == f'{network_url}/networks'
        assert options['proxies'].get('http') == (proxy if environment_proxy and not bypass else None)
        response = Response()
        response.request = request
        response.url = request.url
        response.status_code = 200
        response._content = b'{"networks": [{"id": "fixture"}]}'
        return response

    mocker.patch.object(Session, 'send', autospec=True, side_effect=send)
    check = OpenStackControllerLegacyCheck('openstack_controller', {}, [{'openstack_cloud_name': 'monitor'}])
    check.init_api(check.instance, KEYSTONE, [])

    assert check.get_networks() == [{'id': 'fixture'}]


def test_named_cloud_reuses_aggregates_only_within_one_run(
    named_cloud: Callable[..., OpenStackControllerLegacyCheck],
    fake_http: FakeHTTPClient,
    dd_run_check: Callable[..., None],
):
    """Hypervisor and server enrichment should share data without keeping stale aggregate tags on the next run."""
    check = named_cloud()
    check.instance.update(collect_project_metrics=False, collect_network_metrics=False, collect_hypervisor_load=False)
    host = 'hypervisor.example.test'
    server = {
        'id': 'vm',
        'name': 'vm-name',
        'tenant_id': PROJECT['id'],
        'status': 'ACTIVE',
        'OS-EXT-SRV-ATTR:hypervisor_hostname': host,
        'OS-EXT-AZ:availability_zone': 'zone',
        'flavor': {'disk': 20, 'vcpus': 2, 'ram': 4096, 'ephemeral': 0, 'swap': 0},
    }
    for path, payload in [
        ('servers/detail', {'servers': [server]}),
        (
            'os-hypervisors/detail',
            {
                'hypervisors': [
                    {
                        'id': 'hv',
                        'hypervisor_hostname': host,
                        'hypervisor_type': 'QEMU',
                        'status': 'enabled',
                        'state': 'up',
                    }
                ]
            },
        ),
        ('servers/vm/diagnostics', {'num_cpus': 2}),
    ]:
        fake_http.register_response('GET', f'{NOVA}/{path}', FakeHTTPResponse(json_result=payload))

    aggregate_url = f'{NOVA}/os-aggregates'
    for run, name in enumerate(('first', 'updated'), start=1):
        payload = {'aggregates': [{'name': name, 'availability_zone': 'aggregate-zone', 'hosts': [host]}]}
        fake_http.register_response('GET', aggregate_url, FakeHTTPResponse(json_result=payload))
        dd_run_check(check)

        assert check.get_external_host_tags() == [
            (
                'vm-name',
                {'openstack': [f'aggregate:{name}', 'availability_zone:aggregate-zone', 'availability_zone:zone']},
            )
        ]
        assert sum(req.url == aggregate_url for req in fake_http.requests) == run


@pytest.mark.parametrize('max_microversion', ['2.46', '2.96'])
def test_named_cloud_collects_project_and_compute_metrics(
    named_cloud: Callable[..., OpenStackControllerLegacyCheck],
    fake_http: FakeHTTPClient,
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    record_http_get_headers: list[tuple[str, HTTPHeaders]],
    max_microversion: str,
):
    """Versioning, filters or resource-shape mistakes can silently drop limits, load or server enrichment."""
    check = named_cloud(max_microversion=max_microversion, override=max_microversion == '2.96')
    check.instance['collect_network_metrics'] = False
    check.instance['exclude_server_ids'] = ['excluded']
    old = max_microversion == '2.46'
    flavor = {'disk': 20, 'vcpus': 2, 'ram': 4096}
    server = {
        'id': 'vm',
        'name': 'vm-name',
        'tenant_id': PROJECT['id'],
        'status': 'ACTIVE',
        'OS-EXT-SRV-ATTR:hypervisor_hostname': 'hypervisor.example.test',
        'OS-EXT-AZ:availability_zone': 'zone',
        'flavor': {'id': 'small'} if old else {**flavor, 'ephemeral': 3, 'swap': 0, 'original_name': 'small'},
    }
    first_server = {**server, 'id': 'vm-first', 'name': 'vm-first-name'}
    uptime = ' 16:53:48 up 1 day, 21:34,  3 users,  load average: 0.04, 0.14, 0.19\n'
    hypervisor = {
        'id': 'hv',
        'hypervisor_hostname': 'hypervisor.example.test',
        'hypervisor_type': 'QEMU',
        'status': 'enabled',
        'state': 'up',
    }
    if old:
        hypervisor['vcpus'] = 4
    else:
        hypervisor['uptime'] = uptime
    initial_query = {'all_tenants': True, 'status': 'ACTIVE'}
    responses = [
        (f'{NOVA}/limits', {'limits': {'absolute': {'maxTotalInstances': 8, 'totalRAMUsed': 4096}}}),
        (f'{NEUTRON}/quotas/monitored/details', {'quota': {'floatingip': {'used': 2, 'limit': 7, 'reserved': 1}}}),
        (
            f'{NOVA}/servers/detail',
            {
                'servers': [first_server, {**server, 'id': 'excluded', 'name': 'excluded-name'}],
                'servers_links': [{'rel': 'next', 'href': '?limit=2&marker=excluded'}],
            },
        ),
        (f'{NOVA}/servers/detail', {'servers': [server], 'servers_links': []}),
        (f'{NOVA}/os-hypervisors/detail', {'hypervisors': [hypervisor]}),
        (
            f'{NOVA}/os-aggregates',
            {
                'aggregates': [
                    {
                        'id': 12,
                        'name': 'aggregate',
                        'availability_zone': 'aggregate-zone',
                        'hosts': ['hypervisor.example.test'],
                    }
                ]
            },
        ),
    ]
    diagnostics = {'cpu0_time': 123} if old else {'num_cpus': 2, 'cpu_details': []}
    for server_id in ('vm-first', 'vm', 'vm'):
        fake_http.register_response(
            'GET', f'{NOVA}/servers/{server_id}/diagnostics', FakeHTTPResponse(json_result=diagnostics), once=True
        )
    if old:
        responses += [
            (f'{NOVA}/os-hypervisors/hv/uptime', {'hypervisor': {'id': 'hv', 'uptime': uptime}}),
            (
                f'{NOVA}/flavors/detail',
                {'flavors': [{'id': 'small', **flavor, 'OS-FLV-EXT-DATA:ephemeral': 3, 'swap': ''}]},
            ),
        ]
    for uri, payload in responses:
        # Aggregate enrichment is read by more than one legacy collector.
        fake_http.register_response(
            'GET', uri, FakeHTTPResponse(json_result=payload), once=not uri.endswith('/os-aggregates')
        )

    dd_run_check(check)

    assert check.get_server_diagnostics('vm') == ({} if old else diagnostics)
    fake_http.assert_all_responses_consumed()
    assert [r.options['params'] for r in fake_http.requests if r.url == f'{NOVA}/limits'] == [
        {'tenant_id': 'monitored'}
    ]
    assert [r.options['params'] for r in fake_http.requests if r.url == f'{NOVA}/servers/detail'] == [
        initial_query,
        {**initial_query, 'limit': ['2'], 'marker': ['excluded']},
    ]
    versions = {
        '/servers/detail': max_microversion,
        '/servers/vm-first/diagnostics': '2.46' if old else '2.48',
        '/servers/vm/diagnostics': '2.46' if old else '2.48',
        '/os-hypervisors/detail': '2.46' if old else '2.88',
        '/os-hypervisors/hv/uptime': '2.46',
        '/os-aggregates': '2.46' if old else '2.81',
        '/flavors/detail': '2.46',
    }
    for uri, headers in record_http_get_headers:
        assert headers['X-Auth-Token'] == 'fixture-token-1'
        version = versions.get(uri.removeprefix(NOVA))
        assert headers.get('OpenStack-API-Version') == (f'compute {version}' if version else None)
        assert headers.get('X-OpenStack-Nova-API-Version') == version
    project_tags = ['tenant_id:monitored', 'project_name:workload', 'team:fixture']
    for metric, value in [
        ('max_total_instances', 8),
        ('total_ram_used', 4096),
        ('total_floating_ips_used', 2),
        ('max_total_floating_ips', 7),
    ]:
        aggregator.assert_metric(f'openstack.nova.limits.{metric}', value=value, tags=project_tags, count=1)
    aggregator.assert_service_check('openstack.nova.hypervisor.up', status=check.OK, hostname='hypervisor.example.test')
    aggregator.assert_metric('openstack.nova.hypervisor_load.1', value=0.04, count=1)
    aggregator.assert_metric('openstack.nova.server.cpu0_time', count=0)
    for included in (first_server, server):
        for metric, value in [('disk', 20), ('vcpus', 2), ('ram', 4096), ('ephemeral', 3), ('swap', 0)]:
            aggregator.assert_metric(
                f'openstack.nova.server.flavor.{metric}',
                value=value,
                hostname=included['id'],
                count=1,
                tags=[
                    'nova_managed_server',
                    f'server_name:{included["name"]}',
                    'aggregate:aggregate',
                    'availability_zone:zone',
                    'availability_zone:aggregate-zone',
                    'project_name:workload',
                    'hypervisor:hypervisor.example.test',
                    'team:fixture',
                ],
            )
    aggregator.assert_metric('openstack.nova.server.flavor.disk', hostname='excluded', count=0)
    assert dict(check.get_external_host_tags()) == {
        included['name']: {
            'openstack': ['aggregate:aggregate', 'availability_zone:aggregate-zone', 'availability_zone:zone']
        }
        for included in (first_server, server)
    }

    changes_since = '2026-12-01T00:00:00Z'
    fake_http.register_response(
        'GET',
        f'{NOVA}/servers/detail',
        FakeHTTPResponse(json_result={'servers': [{**server, 'status': 'SHUTOFF'}]}),
        once=True,
    )
    updated = check.update_servers_cache(check.servers_cache['servers'], {'monitored': 'workload'}, changes_since)
    assert set(updated) == {'vm-first'}
    assert fake_http.requests[-1].options['params'] == {'all_tenants': True, 'changes-since': changes_since}
