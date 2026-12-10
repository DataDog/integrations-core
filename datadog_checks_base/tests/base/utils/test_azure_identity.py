# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import traceback
from json import JSONDecodeError
from urllib.parse import parse_qs

import pytest

from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils import azure_identity
from datadog_checks.base.utils.azure_identity import AzureIdentityError, get_azure_token
from datadog_checks.base.utils.http_exceptions import HTTPClientTimeoutError

from .http.common import RequestsTransport

pytestmark = pytest.mark.unit

SCOPE = 'https://database.windows.net//.default'
RESOURCE = 'https://database.windows.net/'
VM_URL = 'http://169.254.169.254/metadata/identity/oauth2/token'
ARC_URL = 'http://127.0.0.1:40342/metadata/identity/oauth2/token'
NOW = 1_800_000_000
TOKEN = 'fake-access-token'


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in (
        'AZURE_AUTHORITY_HOST',
        'AZURE_CLIENT_ID',
        'AZURE_TENANT_ID',
        'AZURE_FEDERATED_TOKEN_FILE',
        'AZURE_POD_IDENTITY_AUTHORITY_HOST',
        'IDENTITY_ENDPOINT',
        'IDENTITY_HEADER',
        'IDENTITY_SERVER_THUMBPRINT',
        'IMDS_ENDPOINT',
        'MSI_ENDPOINT',
        'MSI_SECRET',
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(azure_identity, 'time', lambda: NOW)


@pytest.fixture
def http(monkeypatch):
    client = FakeHTTPClient()
    monkeypatch.setattr(azure_identity, 'create_http_client', lambda *args, **kwargs: client)
    return client


@pytest.fixture
def workload(tmp_path, monkeypatch):
    assertion = tmp_path / 'projected-token'
    assertion.write_text('fake-assertion', encoding='utf-8')
    monkeypatch.setenv('AZURE_FEDERATED_TOKEN_FILE', str(assertion))
    monkeypatch.setenv('AZURE_TENANT_ID', 'env-tenant')
    monkeypatch.setenv('AZURE_CLIENT_ID', 'env-client')
    return assertion


@pytest.fixture
def arc(tmp_path, monkeypatch):
    monkeypatch.setenv('IDENTITY_ENDPOINT', 'http://localhost:40342/metadata/identity/oauth2/token')
    monkeypatch.setenv('IMDS_ENDPOINT', 'http://localhost:40342')
    key_dir = tmp_path / 'tokens'
    key_dir.mkdir()
    monkeypatch.setattr(azure_identity, '_arc_key_directory', lambda: key_dir)
    return key_dir


@pytest.mark.parametrize('client_id', [None, 'assigned-client'])
def test_vm_identity(http, monkeypatch, client_id):
    monkeypatch.setenv('AZURE_CLIENT_ID', 'not-a-vm-selector')
    params = {'api-version': '2018-02-01', 'resource': RESOURCE}
    if client_id:
        params['client_id'] = client_id
    http.register_response(
        'GET', VM_URL, FakeHTTPResponse(json_result={'access_token': TOKEN, 'expires_on': str(NOW + 90)})
    )

    token = get_azure_token(SCOPE, client_id=client_id)

    assert token.token == TOKEN
    assert token.expires_on == NOW + 90
    assert TOKEN not in repr(token)
    assert len(http.requests) == 1
    assert http.requests[0].options['params'] == params
    assert http.requests[0].options['headers'] == {'Metadata': 'true'}


@pytest.mark.parametrize(
    ('auth_type', 'client_id', 'tenant_id', 'authority', 'expected_client', 'expected_tenant'),
    [
        ('workload_identity', None, None, None, 'env-client', 'env-tenant'),
        (
            'workload_identity',
            'config-client',
            'config-tenant',
            'login.microsoftonline.us',
            'config-client',
            'config-tenant',
        ),
        (
            'managed_identity',
            'config-client',
            None,
            'https://login.microsoftonline.com/',
            'config-client',
            'env-tenant',
        ),
    ],
)
def test_workload_identity(
    http, monkeypatch, workload, auth_type, client_id, tenant_id, authority, expected_client, expected_tenant
):
    if authority:
        monkeypatch.setenv('AZURE_AUTHORITY_HOST', authority)
    host = authority.removeprefix('https://').rstrip('/') if authority else 'login.microsoftonline.com'
    url = f'https://{host}/{expected_tenant}/oauth2/v2.0/token'
    http.register_response('POST', url, FakeHTTPResponse(json_result={'access_token': TOKEN, 'expires_in': 90}))

    token = get_azure_token(SCOPE, auth_type=auth_type, client_id=client_id, tenant_id=tenant_id)

    assert token.token == TOKEN
    assert token.expires_on == NOW + 90
    assert len(http.requests) == 1
    assert http.requests[0].options['data'] == {
        'client_id': expected_client,
        'scope': SCOPE,
        'grant_type': 'client_credentials',
        'client_assertion_type': 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',
        'client_assertion': 'fake-assertion',
    }


def test_workload_identity_reads_rotated_assertion(http, workload):
    url = 'https://login.microsoftonline.com/env-tenant/oauth2/v2.0/token'
    http.register_response('POST', url, FakeHTTPResponse(json_result={'access_token': TOKEN, 'expires_in': 90}))
    get_azure_token(SCOPE, auth_type='workload_identity')
    workload.write_text('rotated-fake-assertion', encoding='utf-8')
    get_azure_token(SCOPE, auth_type='workload_identity')

    assert [request.options['data']['client_assertion'] for request in http.requests] == [
        'fake-assertion',
        'rotated-fake-assertion',
    ]


@pytest.mark.parametrize(
    'expiry', [{'expires_in': '90', 'expires_on': '12/10/2026 20:00:00 +00:00'}, {'expires_on': NOW + 90}]
)
def test_arc_identity(http, arc, expiry):
    key = arc / 'challenge.key'
    key.write_text('fake-arc-key', encoding='utf-8')
    challenge = FakeHTTPResponse(status_code=401, headers={'wWw-Authenticate': f'Basic realm="{key}"'})
    response = FakeHTTPResponse(json_result={'access_token': TOKEN, **expiry})
    http.register_response('GET', ARC_URL, challenge, once=True)
    http.register_response('GET', ARC_URL, response, once=True)

    token = get_azure_token(SCOPE)

    assert token.token == TOKEN
    assert token.expires_on == NOW + 90
    assert len(http.requests) == 2
    first, second = http.requests
    assert first.options['params'] == second.options['params'] == {'api-version': '2020-06-01', 'resource': RESOURCE}
    assert first.options['headers'] == {'Metadata': 'true'}
    assert second.options['headers'] == {'Metadata': 'true', 'Authorization': 'Basic fake-arc-key'}


@pytest.mark.parametrize(
    ('name', 'value'),
    [
        ('IDENTITY_ENDPOINT', 'http://localhost:40342/metadata/identity/oauth2/token'),  # Incomplete Arc environment.
        ('IMDS_ENDPOINT', 'http://localhost:40342'),
        ('IDENTITY_HEADER', 'unrecognized-environment'),
        ('MSI_ENDPOINT', 'http://localhost:5000/token'),
        ('AZURE_POD_IDENTITY_AUTHORITY_HOST', 'http://localhost:5000'),
        ('AZURE_FEDERATED_TOKEN_FILE', '/projected-token'),  # Incomplete workload environment.
    ],
)
def test_managed_identity_does_not_fall_back(http, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(AzureIdentityError):
        get_azure_token(SCOPE)
    assert not http.requests


@pytest.mark.parametrize('case', ['client_id', 'remote', 'credentials_in_url', 'conflicting_environment'])
def test_arc_rejects_ineligible_identity_before_http(http, monkeypatch, arc, case):
    client_id = None
    if case == 'client_id':
        client_id = 'user-assigned-client'
    elif case == 'conflicting_environment':
        monkeypatch.setenv('IDENTITY_HEADER', 'app-service-header')
    else:
        host = 'example.invalid:40342' if case == 'remote' else 'credentials@localhost:40342'
        monkeypatch.setenv('IDENTITY_ENDPOINT', f'http://{host}/metadata/identity/oauth2/token')
    with pytest.raises(AzureIdentityError):
        get_azure_token(SCOPE, client_id=client_id)
    assert not http.requests


@pytest.mark.parametrize(
    'case', ['wrong_scheme', 'outside', 'traversal', 'symlink', 'large', 'header_injection', 'missing']
)
def test_arc_rejects_unsafe_challenge_without_sending_credentials(http, arc, case):
    key = arc / 'challenge.key'
    if case == 'outside':
        key = arc.parent / key.name
    elif case == 'traversal':
        key = arc / '..' / key.name
    if case == 'symlink':
        target = arc.parent / key.name
        target.write_text('fake-file-contents', encoding='utf-8')
        key.symlink_to(target)
    elif case != 'missing':
        text = {'large': 'x' * 4097, 'header_injection': 'fake-key\nOther-Header: injected'}.get(case, 'fake-key')
        key.write_text(text, encoding='utf-8')
    scheme = 'Bearer' if case == 'wrong_scheme' else 'Basic'
    http.register_response(
        'GET', ARC_URL, FakeHTTPResponse(status_code=401, headers={'WWW-Authenticate': f'{scheme} realm={key}'})
    )

    with pytest.raises(AzureIdentityError, match='challenge') as exc:
        get_azure_token(SCOPE)

    assert str(key) not in str(exc.value)
    assert len(http.requests) == 1


@pytest.mark.parametrize('case', ['authority', 'tenant', 'missing_file', 'empty_file'])
def test_workload_rejects_unsafe_or_unusable_configuration(http, workload, monkeypatch, case):
    if case == 'authority':
        monkeypatch.setenv('AZURE_AUTHORITY_HOST', 'https://login.microsoftonline.com.example.invalid')
    elif case == 'tenant':
        monkeypatch.setenv('AZURE_TENANT_ID', '../../other-path')
    elif case == 'missing_file':
        workload.unlink()
    else:
        workload.write_text('', encoding='utf-8')
    with pytest.raises(AzureIdentityError):
        get_azure_token(SCOPE, auth_type='workload_identity')
    assert not http.requests


@pytest.mark.parametrize(
    'response',
    [
        FakeHTTPResponse(status_code=307, headers={'Location': 'https://example.invalid'}, text=TOKEN),
        FakeHTTPResponse(status_code=403, text=TOKEN),
        FakeHTTPResponse(json_error=JSONDecodeError(f'invalid JSON {TOKEN}', TOKEN, 0)),
        FakeHTTPResponse(json_result=[TOKEN]),
        FakeHTTPResponse(json_result={'access_token': '', 'expires_on': NOW + 90}),
        FakeHTTPResponse(json_result={'access_token': TOKEN}),
        FakeHTTPResponse(json_result={'access_token': TOKEN, 'expires_on': NOW}),
        FakeHTTPResponse(json_result={'access_token': TOKEN, 'expires_on': TOKEN}),
        FakeHTTPResponse(json_result={'access_token': TOKEN, 'expires_on': NOW + 90.5}),
        HTTPClientTimeoutError(TOKEN),
    ],
)
def test_invalid_exchange_never_exposes_response_details(http, caplog, response):
    http.register_response('GET', VM_URL, response)
    with pytest.raises(AzureIdentityError) as exc:
        get_azure_token(SCOPE)
    assert TOKEN not in ''.join(traceback.format_exception(exc.value))
    assert TOKEN not in caplog.text
    assert exc.value.__context__ is None
    assert len(http.requests) == 1


@pytest.mark.parametrize('auth_type', ['managed_identity', 'workload_identity'])
def test_credentials_are_not_forwarded_by_transport(monkeypatch, mocker, caplog, request, tmp_path, auth_type):
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.example.invalid:8080')
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example.invalid:8080')
    monkeypatch.setenv('ALL_PROXY', 'http://proxy.example.invalid:8080')
    monkeypatch.setenv('NO_PROXY', '')
    netrc = tmp_path / 'netrc'
    netrc.write_text('default login ambient-user password ambient-password\n', encoding='utf-8')
    monkeypatch.setenv('NETRC', str(netrc))
    monkeypatch.setenv('REQUESTS_CA_BUNDLE', str(tmp_path / 'ambient-ca.pem'))
    transport = RequestsTransport()
    if auth_type == 'managed_identity':
        key = request.getfixturevalue('arc') / 'challenge.key'
        key.write_text('fake-arc-key', encoding='utf-8')
        transport.respond(status_code=401, headers={'WWW-Authenticate': f'Basic realm={key}'})
    else:
        request.getfixturevalue('workload')
    transport.respond(status_code=307, headers={'Location': 'https://redirect.example.invalid/'})
    send = mocker.patch('requests.adapters.HTTPAdapter.send', side_effect=transport.send)

    with caplog.at_level('DEBUG'), pytest.raises(AzureIdentityError, match='HTTP 307'):
        get_azure_token(SCOPE, auth_type=auth_type)

    assert send.call_count == (2 if auth_type == 'managed_identity' else 1)
    assert all(not any(call.kwargs['proxies'].values()) for call in send.call_args_list)
    authorized = transport.requests[-1]
    if auth_type == 'managed_identity':
        assert authorized.url.startswith(ARC_URL + '?')
        assert 'Authorization' not in transport.requests[0].headers
        assert authorized.headers['Authorization'] == 'Basic fake-arc-key'
    else:
        assert authorized.url == 'https://login.microsoftonline.com/env-tenant/oauth2/v2.0/token'
        assert 'Authorization' not in authorized.headers
        assert parse_qs(authorized.body)['client_assertion'] == ['fake-assertion']
        assert send.call_args.kwargs['verify'] is True
    assert 'fake-arc-key' not in caplog.text
    assert 'fake-assertion' not in caplog.text
