# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes, serialization

from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils import azure
from datadog_checks.base.utils.http_exceptions import (
    HTTPClientConnectionError,
    HTTPClientConnectTimeoutError,
    HTTPClientSSLError,
)

from .http.common import cert_builder, cert_name, private_key, run_server, write_cert

SCOPE = 'https://database.windows.net/.default'
RESOURCE = 'https://database.windows.net'
HOSTED = 'http://identity.example.test/token'
MSI = 'http://msi.example.test/token'
IMDS = 'http://169.254.169.254/metadata/identity/oauth2/token'
ARC = 'http://localhost:40342/metadata/identity/oauth2/token'
TOKEN_PAYLOAD = {'access_token': 'synthetic-token', 'expires_on': '2000000000'}


@pytest.fixture(autouse=True)
def clean_identity_environment(monkeypatch):
    for name in (
        'IDENTITY_ENDPOINT',
        'IDENTITY_HEADER',
        'IDENTITY_SERVER_THUMBPRINT',
        'IMDS_ENDPOINT',
        'MSI_ENDPOINT',
        'MSI_SECRET',
        'AZURE_AUTHORITY_HOST',
        'AZURE_CLIENT_ID',
        'AZURE_FEDERATED_TOKEN_FILE',
        'AZURE_TENANT_ID',
        'AZURE_POD_IDENTITY_AUTHORITY_HOST',
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def http(monkeypatch):
    client = FakeHTTPClient()

    def create_http_client(instance, init_config, remapper, *, agnostic, tls_server_fingerprint):
        assert agnostic
        assert tls_server_fingerprint is None
        assert init_config == {'use_agent_proxy': False}
        assert not remapper
        return client

    monkeypatch.setattr(azure, 'create_http_client', create_http_client)
    return client


@pytest.fixture
def workload_environment(monkeypatch, tmp_path):
    token_file = tmp_path / 'assertion'
    token_file.write_text('synthetic-assertion', encoding='utf-8')
    monkeypatch.setenv('AZURE_AUTHORITY_HOST', 'https://authority.example.test/')
    monkeypatch.setenv('AZURE_TENANT_ID', 'environment-tenant')
    monkeypatch.setenv('AZURE_CLIENT_ID', 'environment-client')
    monkeypatch.setenv('AZURE_FEDERATED_TOKEN_FILE', str(token_file))
    return token_file


# A wrong endpoint, API version, selector, or resource would break authentication or use the wrong identity.
@pytest.mark.parametrize(
    'env,client_id,method,url,options',
    [
        (
            {},
            None,
            'GET',
            IMDS,
            {'params': {'api-version': '2018-02-01', 'resource': RESOURCE}, 'headers': {'Metadata': 'true'}},
        ),
        (
            {'AZURE_POD_IDENTITY_AUTHORITY_HOST': 'http://pod-identity.example.test/'},
            'configured-client',
            'GET',
            'http://pod-identity.example.test/metadata/identity/oauth2/token',
            {
                'params': {'api-version': '2018-02-01', 'resource': RESOURCE, 'client_id': 'configured-client'},
                'headers': {'Metadata': 'true'},
            },
        ),
        (
            {
                'IDENTITY_ENDPOINT': HOSTED,
                'IDENTITY_HEADER': 'synthetic-header',
                'IMDS_ENDPOINT': ARC,
                'MSI_ENDPOINT': MSI,
                'MSI_SECRET': 'synthetic-secret',
            },
            'configured-client',
            'GET',
            HOSTED,
            {
                'params': {'api-version': '2019-08-01', 'resource': RESOURCE, 'client_id': 'configured-client'},
                'headers': {'X-IDENTITY-HEADER': 'synthetic-header', 'Metadata': 'true'},
            },
        ),
        (
            {'MSI_ENDPOINT': MSI, 'MSI_SECRET': 'synthetic-secret'},
            'configured-client',
            'GET',
            MSI,
            {
                'params': {'api-version': '2017-09-01', 'resource': RESOURCE, 'clientid': 'configured-client'},
                'headers': {'secret': 'synthetic-secret'},
            },
        ),
        ({'MSI_ENDPOINT': MSI}, None, 'POST', MSI, {'data': {'resource': RESOURCE}, 'headers': {'Metadata': 'true'}}),
    ],
    ids=['imds-system', 'imds-client', 'app-service-over-arc-and-ml', 'ml-client', 'cloud-shell'],
)
@pytest.mark.parametrize('denied', [False, True], ids=['token', 'denied'])
def test_managed_identity(http, monkeypatch, env, client_id, method, url, options, denied):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    http.register_response(
        method,
        url,
        FakeHTTPResponse(
            status_code=403 if denied else 200,
            json_result=TOKEN_PAYLOAD,
        ),
        match_options={'allow_redirects': False, **options},
        once=True,
    )

    if denied:
        with pytest.raises(azure.AzureTokenError, match='403') as error:
            azure.get_azure_access_token(SCOPE, client_id=client_id)
        assert 'synthetic-token' not in str(error.value)
    else:
        token = azure.get_azure_access_token(SCOPE, client_id=client_id)
        assert (token.token, token.expires_on) == ('synthetic-token', 2000000000)
        assert token.token not in repr(token)
    assert http.trust_env is False
    assert len(http.requests) == 1
    http.assert_all_responses_consumed()


# Explicit workload identity must override hosted identity and use the requested tenant, client and unchanged scope.
@pytest.mark.parametrize('mode', ['auto', 'auto-selected-client', 'explicit-over-hosted'])
@pytest.mark.parametrize('denied', [False, True], ids=['token', 'denied'])
def test_workload_identity(http, workload_environment, monkeypatch, mode, denied):
    options = {}
    tenant, client = 'environment-tenant', 'environment-client'
    if mode != 'auto':
        client = 'configured-client'
        options['client_id'] = client
    if mode == 'explicit-over-hosted':
        monkeypatch.setenv('IDENTITY_ENDPOINT', HOSTED)
        monkeypatch.setenv('IDENTITY_HEADER', 'synthetic-header')
        tenant = 'configured-tenant'
        options.update(workload_identity=True, tenant_id=tenant)
    url = f'https://authority.example.test/{tenant}/oauth2/v2.0/token'
    monkeypatch.setattr(azure, 'time', lambda: 1000)
    response = FakeHTTPResponse(
        status_code=401 if denied else 200,
        json_result={'access_token': 'synthetic-token', 'expires_in': 3600},
    )
    http.register_response(
        'POST',
        url,
        response,
        match_options={
            'allow_redirects': False,
            'data': {
                'scope': SCOPE,
                'client_id': client,
                'grant_type': 'client_credentials',
                'client_assertion_type': 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',
                'client_assertion': 'synthetic-assertion',
            },
        },
        once=True,
    )
    if denied:
        with pytest.raises(azure.AzureTokenError, match='401'):
            azure.get_azure_access_token(SCOPE, **options)
    else:
        token = azure.get_azure_access_token(SCOPE, **options)
        assert (token.token, token.expires_on) == ('synthetic-token', 4600)
    http.assert_all_responses_consumed()


# Postgres and SQL Server have different default scopes; the helper must neither guess nor append a default.
@pytest.mark.parametrize(
    'scope,resource',
    [
        ('https://ossrdbms-aad.database.windows.net/.default', 'https://ossrdbms-aad.database.windows.net'),
        ('https://audience.example.test/path/.default', 'https://audience.example.test/path'),
        ('https://audience.example.test/path', 'https://audience.example.test/path'),
    ],
)
def test_managed_identity_resource(http, scope, resource):
    http.register_response(
        'GET',
        IMDS,
        FakeHTTPResponse(json_result=TOKEN_PAYLOAD),
        match_options={'params': {'api-version': '2018-02-01', 'resource': resource}},
    )
    assert azure.get_azure_access_token(scope).token == 'synthetic-token'


# Partial hosted configuration must not accidentally fall back to another principal.
def test_partial_hosted_environment_does_not_fall_back(http, workload_environment, monkeypatch):
    monkeypatch.setenv('IDENTITY_ENDPOINT', HOSTED)
    monkeypatch.setenv('MSI_ENDPOINT', MSI)
    with pytest.raises(azure.AzureTokenError, match='incomplete'):
        azure.get_azure_access_token(SCOPE)
    assert not http.requests


# IMDS retries transient statuses on the same endpoint, with a separate connect and read timeout.
@pytest.mark.parametrize(
    'statuses,delays',
    [
        ([404, 429, 503, 200], [1.6, 3.2]),
        ([410, 410, 410, 410, 410, 410], [5, 10, 20, 40]),
        ([503, 403], []),
    ],
    ids=['transient-recovery', 'extended-410-and-limit', 'terminal'],
)
def test_imds_retry_policy(http, monkeypatch, statuses, delays):
    waits = []
    monkeypatch.setattr(azure, 'sleep', waits.append, raising=False)
    for status in statuses:
        http.register_response('GET', IMDS, FakeHTTPResponse(status_code=status, json_result=TOKEN_PAYLOAD), once=True)
    if statuses[-1] == 200:
        assert azure.get_azure_access_token(SCOPE).token == 'synthetic-token'
    else:
        with pytest.raises(azure.AzureTokenError, match=str(statuses[-1])):
            azure.get_azure_access_token(SCOPE)
    assert len(http.requests) == len(statuses)
    assert all(request.options['timeout'] == (2, 10) for request in http.requests)
    assert waits == delays


@pytest.mark.parametrize('error', [HTTPClientConnectTimeoutError('connect timeout'), HTTPClientSSLError('TLS error')])
def test_imds_does_not_retry_transport_failures(http, error):
    http.register_response('GET', IMDS, error)
    with pytest.raises(azure.AzureTokenError, match='could not connect or complete'):
        azure.get_azure_access_token(SCOPE)
    assert len(http.requests) == 1


def test_hosted_identity_does_not_retry_transient_status(http, monkeypatch):
    monkeypatch.setenv('IDENTITY_ENDPOINT', HOSTED)
    monkeypatch.setenv('IDENTITY_HEADER', 'synthetic-header')
    http.register_response('GET', HOSTED, FakeHTTPResponse(status_code=503))
    with pytest.raises(azure.AzureTokenError, match='503'):
        azure.get_azure_access_token(SCOPE)
    assert len(http.requests) == 1


# The real Azure helper must pass the normalized pin and the identity request to the shared client.
def test_service_fabric_token_exchange(monkeypatch, workload_environment, caplog, tmp_path):
    requests_seen = []
    handshakes = []

    class TokenHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests_seen.append((parse_qs(urlsplit(self.path).query), self.headers.get('Secret')))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(TOKEN_PAYLOAD).encode())

        def log_message(self, *args):
            pass

    key = private_key()
    name = cert_name('self-signed Service Fabric fixture')
    certificate = cert_builder(name, name, key).sign(key, hashes.SHA256())
    cert_path, key_path = tmp_path / 'certificate.pem', tmp_path / 'key.pem'
    write_cert(cert_path, certificate)
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_context.load_cert_chain(cert_path, key_path)
    ssl_context.sni_callback = lambda *args: handshakes.append(True)
    server = ThreadingHTTPServer(('127.0.0.1', 0), TokenHandler)
    server.socket = ssl_context.wrap_socket(server.socket, server_side=True)
    host = f'127.0.0.1:{server.server_port}'
    fingerprint = certificate.fingerprint(hashes.SHA1()).hex().upper()
    secret = 'synthetic-service-fabric-secret'
    monkeypatch.setenv('IDENTITY_ENDPOINT', f'https://{host}/token')
    monkeypatch.setenv('IDENTITY_HEADER', secret)
    monkeypatch.setenv(
        'IDENTITY_SERVER_THUMBPRINT', ':'.join(fingerprint[i : i + 2] for i in range(0, len(fingerprint), 2))
    )
    with run_server(server):
        token = azure.get_azure_access_token(SCOPE)
    assert (token.token, token.expires_on) == ('synthetic-token', 2000000000)
    assert requests_seen == [({'api-version': ['2019-07-01-preview'], 'resource': [RESOURCE]}, secret)]
    assert len(handshakes) == 1
    assert secret not in caplog.text


@pytest.mark.parametrize(
    'client_id,thumbprint,error_text',
    [
        (None, 'synthetic-thumbprint', 'fingerprint'),
        ('configured-client', '1' * 40, 'client ID'),
    ],
)
def test_service_fabric_rejects_invalid_configuration(
    monkeypatch, workload_environment, caplog, client_id, thumbprint, error_text
):
    for name, value in {
        'IDENTITY_ENDPOINT': 'https://identity.example.test/token',
        'IDENTITY_HEADER': 'synthetic-service-fabric-secret',
        'IDENTITY_SERVER_THUMBPRINT': thumbprint,
        'IMDS_ENDPOINT': ARC,
        'MSI_ENDPOINT': MSI,
        'MSI_SECRET': 'synthetic-ml-secret',
    }.items():
        monkeypatch.setenv(name, value)

    def unexpected_client(*args, **kwargs):
        pytest.fail('Service Fabric must not construct an HTTP client')

    monkeypatch.setattr(azure, 'create_http_client', unexpected_client)
    with pytest.raises(azure.AzureTokenError, match=f'Service Fabric.*{error_text}') as error:
        azure.get_azure_access_token(SCOPE, client_id=client_id)
    assert 'synthetic-service-fabric-secret' not in str(error.value)
    assert 'synthetic-service-fabric-secret' not in caplog.text


@pytest.mark.parametrize('mode', ['arc', 'cloud-shell'])
def test_system_assigned_modes_reject_client_id(http, monkeypatch, mode):
    if mode == 'arc':
        monkeypatch.setenv('IDENTITY_ENDPOINT', ARC)
        monkeypatch.setenv('IMDS_ENDPOINT', 'http://localhost:40342')
    else:
        monkeypatch.setenv('MSI_ENDPOINT', MSI)
    with pytest.raises(azure.AzureTokenError, match='client ID'):
        azure.get_azure_access_token(SCOPE, client_id='configured-client')
    assert not http.requests


# Only an authorized HIMDS challenge can trigger the second request, and only to the original endpoint.
@pytest.mark.parametrize('challenge', ['valid', 'wrong-directory', 'oversized', 'symlink', 'no-challenge'])
def test_arc_challenge(http, monkeypatch, tmp_path, workload_environment, challenge):
    monkeypatch.setenv('IDENTITY_ENDPOINT', ARC)
    monkeypatch.setenv('IMDS_ENDPOINT', 'http://localhost:40342')
    monkeypatch.setenv('MSI_ENDPOINT', MSI)
    token_dir = tmp_path / 'himds'
    token_dir.mkdir()
    monkeypatch.setattr(azure, '_arc_token_directory', lambda: token_dir)
    key = token_dir / 'challenge.key'
    if challenge == 'wrong-directory':
        key = tmp_path / 'challenge.key'
    if challenge == 'symlink':
        target = tmp_path / 'other.key'
        target.write_text('synthetic-key', encoding='utf-8')
        key.symlink_to(target)
    else:
        key.write_text('x' * 4097 if challenge == 'oversized' else 'synthetic-key', encoding='utf-8')
    params = {'api-version': '2020-06-01', 'resource': RESOURCE}
    http.register_response(
        'GET',
        ARC,
        FakeHTTPResponse(
            status_code=401,
            headers={
                'www-authenticate': f'Basic realm={key}',
            }
            if challenge != 'no-challenge'
            else {},
        ),
        match_options={
            'params': params,
            'headers': {'Metadata': 'true'},
            'allow_redirects': False,
        },
        once=True,
    )
    if challenge == 'valid':
        http.register_response(
            'GET',
            ARC,
            FakeHTTPResponse(json_result=TOKEN_PAYLOAD),
            match_options={
                'params': params,
                'allow_redirects': False,
                'headers': {'Metadata': 'true', 'Authorization': 'Basic synthetic-key'},
            },
            once=True,
        )
        assert azure.get_azure_access_token(SCOPE).token == 'synthetic-token'
        assert len(http.requests) == 2
    else:
        with pytest.raises(azure.AzureTokenError, match='HIMDS challenge'):
            azure.get_azure_access_token(SCOPE)
        assert len(http.requests) == 1
    http.assert_all_responses_consumed()


@pytest.mark.skipif(sys.platform != 'win32', reason='Exercises the native Windows HIMDS key directory')
@pytest.mark.parametrize('programdata_configured', [True, False], ids=['configured', 'missing'])
def test_arc_windows_himds_directory(http, monkeypatch, tmp_path, programdata_configured):
    monkeypatch.setenv('IDENTITY_ENDPOINT', ARC)
    monkeypatch.setenv('IMDS_ENDPOINT', 'http://localhost:40342')
    if programdata_configured:
        monkeypatch.setenv('PROGRAMDATA', str(tmp_path))
    else:
        monkeypatch.delenv('PROGRAMDATA', raising=False)
    key = tmp_path / 'AzureConnectedMachineAgent' / 'Tokens' / 'challenge.key'
    key.parent.mkdir(parents=True)
    key.write_text('synthetic-key', encoding='utf-8')
    http.register_response(
        'GET',
        ARC,
        FakeHTTPResponse(status_code=401, headers={'www-authenticate': f'Basic realm={key}'}),
        match_options={'headers': {'Metadata': 'true'}},
        once=True,
    )
    if programdata_configured:
        http.register_response(
            'GET',
            ARC,
            FakeHTTPResponse(json_result=TOKEN_PAYLOAD),
            match_options={'headers': {'Metadata': 'true', 'Authorization': 'Basic synthetic-key'}},
            once=True,
        )
        assert azure.get_azure_access_token(SCOPE).token == 'synthetic-token'
        assert len(http.requests) == 2
    else:
        with pytest.raises(azure.AzureTokenError, match='HIMDS challenge directory is not configured'):
            azure.get_azure_access_token(SCOPE)
        assert len(http.requests) == 1
    http.assert_all_responses_consumed()


# A failed request/body must not expose credentials through the exception that callers log.
@pytest.mark.parametrize(
    'response',
    [
        HTTPClientConnectionError('synthetic-secret'),
        FakeHTTPResponse(json_error=json.JSONDecodeError('invalid', 'synthetic-secret', 0)),
        FakeHTTPResponse(json_result={'error_description': 'synthetic-secret'}),
        FakeHTTPResponse(status_code=307, json_result={'access_token': 'synthetic-secret'}),
        FakeHTTPResponse(json_result={'access_token': 'synthetic-secret', 'expires_on': 'synthetic-secret'}),
        FakeHTTPResponse(json_result={'access_token': 'synthetic-secret'}),
    ],
    ids=['network', 'invalid-json', 'missing-token', 'redirect', 'bad-expiration', 'missing-expiration'],
)
def test_sanitized_token_failure(http, response, caplog):
    http.register_response('GET', IMDS, response)
    with pytest.raises(azure.AzureTokenError) as error:
        azure.get_azure_access_token(SCOPE)
    assert 'synthetic-secret' not in str(error.value)
    assert 'synthetic-secret' not in caplog.text
    assert error.value.__cause__ is None


@pytest.mark.parametrize(
    'expires_on,expected',
    [
        ('2000000000', 2000000000),
        ('06/20/2019 02:57:58 +00:00', 1560999478),
        ('1/16/2020 5:24:12 AM +00:00', 1579152252),
        ('synthetic-response-detail', None),
    ],
    ids=['numeric', 'linux-utc', 'windows-utc', 'invalid'],
)
def test_legacy_msi_expiration(http, monkeypatch, caplog, expires_on, expected):
    monkeypatch.setenv('MSI_ENDPOINT', MSI)
    monkeypatch.setenv('MSI_SECRET', 'synthetic-msi-secret')
    http.register_response(
        'GET',
        MSI,
        FakeHTTPResponse(json_result={'access_token': 'synthetic-token', 'expires_on': expires_on}),
        match_options={'params': {'api-version': '2017-09-01', 'resource': RESOURCE}},
        once=True,
    )

    if expected is None:
        with pytest.raises(azure.AzureTokenError, match='invalid or missing expiration') as error:
            azure.get_azure_access_token(SCOPE)
        for secret in (expires_on, 'synthetic-token', 'synthetic-msi-secret'):
            assert secret not in str(error.value)
            assert secret not in caplog.text
    else:
        token = azure.get_azure_access_token(SCOPE)
        assert (token.token, token.expires_on) == ('synthetic-token', expected)
    http.assert_all_responses_consumed()


def test_nonlegacy_msi_rejects_legacy_expiration(http, monkeypatch):
    monkeypatch.setenv('IDENTITY_ENDPOINT', HOSTED)
    monkeypatch.setenv('IDENTITY_HEADER', 'synthetic-header')
    http.register_response(
        'GET',
        HOSTED,
        FakeHTTPResponse(json_result={'access_token': 'synthetic-token', 'expires_on': '06/20/2019 02:57:58 +00:00'}),
        match_options={'params': {'api-version': '2019-08-01', 'resource': RESOURCE}},
        once=True,
    )
    with pytest.raises(azure.AzureTokenError, match='invalid or missing expiration'):
        azure.get_azure_access_token(SCOPE)
    http.assert_all_responses_consumed()


def test_workload_identity_rejects_insecure_authority_before_sending_assertion(http, workload_environment, monkeypatch):
    monkeypatch.setenv('AZURE_AUTHORITY_HOST', 'http://authority.example.test')
    with pytest.raises(azure.AzureTokenError, match='HTTPS'):
        azure.get_azure_access_token(SCOPE)
    assert not http.requests
