# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import base64
import errno
import json
import logging
import os
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread, current_thread
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from requests.exceptions import SSLError

from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.base.utils import kube_client
from datadog_checks.base.utils.http_exceptions import HTTPClientSSLError, HTTPClientStatusError
from datadog_checks.base.utils.kube_client import KubernetesClient, KubernetesConfigError
from datadog_checks.base.utils.models.validation.utils import make_immutable

SERVER = 'https://cluster.example.test/prefix'
OIDC_ISSUER = 'https://issuer.example.test'


def kubeconfig(user=None, **cluster):
    return {
        'current-context': 'selected',
        'contexts': [
            {'name': 'other', 'context': {'cluster': 'unused'}},
            {'name': 'selected', 'context': {'cluster': 'api', 'user': 'account', 'namespace': 'not-a-default'}},
        ],
        'clusters': [{'name': 'api', 'cluster': {'server': SERVER + '/', **cluster}}],
        'users': [{'name': 'account', 'user': user or {}}],
    }


@pytest.fixture
def http(monkeypatch, fake_http):
    def create(instance, init_config, **_):
        return fake_http.create_client(instance=instance, init_config=init_config)

    monkeypatch.setattr(kube_client, 'create_http_client', create)
    return fake_http


@pytest.mark.parametrize(
    'group, version, namespace, resource, name, selector, path',
    [
        ('scheduling.run.ai', 'v2alpha2', None, 'podgroups', None, None, '/apis/scheduling.run.ai/v2alpha2/podgroups'),
        (
            'kueue.x-k8s.io',
            'v1beta2',
            'work',
            'workloads',
            None,
            None,
            '/apis/kueue.x-k8s.io/v1beta2/namespaces/work/workloads',
        ),
        (
            None,
            'v1',
            'gpu',
            'events',
            None,
            'involvedObject.kind=PodGroup,reason=Evict',
            '/api/v1/namespaces/gpu/events',
        ),
        (
            'coordination.k8s.io',
            'v1',
            'system',
            'leases',
            'leader',
            None,
            '/apis/coordination.k8s.io/v1/namespaces/system/leases/leader',
        ),
        (None, 'v1', 'system', 'configmaps', 'leader', None, '/api/v1/namespaces/system/configmaps/leader'),
    ],
)
def test_list_and_read_preserve_scope_and_payload(http, group, version, namespace, resource, name, selector, path):
    payload = {'metadata': {'resourceVersion': '37', 'annotations': {'example': 'record'}}}
    if name is None:
        payload['items'] = [{'metadata': {'name': 'thing'}}]
    http.register_response('GET', SERVER + path, FakeHTTPResponse(json_result=payload))
    with KubernetesClient(kubeconfig=kubeconfig({'token': 'test-token'})) as client:
        if name is None:
            result = client.list(resource, group=group, version=version, namespace=namespace, field_selector=selector)
        else:
            result = client.read(resource, name, group=group, version=version, namespace=namespace)
    assert result == (payload['items'] if name is None else payload)
    (request,) = http.requests
    assert request.options['headers']['Authorization'] == 'Bearer test-token'
    assert request.options['headers']['Accept'] == 'application/json'
    assert request.options['params'] == ({'fieldSelector': selector} if selector else None)


@pytest.mark.parametrize('payload', [{}, {'items': None}, {'items': {}}, {'items': ['not-a-resource']}])
def test_list_rejects_missing_or_invalid_items(http, payload):
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result=payload))
    with KubernetesClient(kubeconfig=kubeconfig()) as client, pytest.raises(ValueError, match='items'):
        client.list('pods')


def test_named_read_does_not_allow_cluster_scope(http):
    with KubernetesClient(kubeconfig=kubeconfig()) as client:
        with pytest.raises(TypeError, match='namespace'):
            client.read('configmaps', 'leader')
        for namespace in (None, ''):
            with pytest.raises(ValueError, match='namespace'):
                client.read('configmaps', 'leader', namespace=namespace)
        for name in (None, ''):
            with pytest.raises(ValueError, match='name'):
                client.read('configmaps', name, namespace='system')
    assert not http.requests


@pytest.mark.parametrize('timeout', [{}, {'timeout': 10}, {'timeout': 30}, {'timeout': None}])
def test_api_timeout_override_is_distinct_from_omission(http, timeout):
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=kubeconfig(), **timeout) as client:
        client.list('pods')
    (request,) = http.requests
    assert {key: value for key, value in request.options.items() if key == 'timeout'} == timeout


def test_status_is_available_without_response_body_in_diagnostic(http):
    http.register_response(
        'GET', SERVER + '/api/v1/pods', FakeHTTPResponse(status_code=404, text='credential-from-server')
    )
    with KubernetesClient(kubeconfig=kubeconfig()) as client, pytest.raises(HTTPClientStatusError) as exc:
        client.list('pods')
    assert exc.value.response.status_code == 404
    assert 'credential-from-server' not in str(exc.value)


def test_kubeconfig_file_resolves_relative_paths_and_prefers_inline_data(http, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path.parent)
    (tmp_path / 'token').write_text('file-token\n')
    (tmp_path / 'key.pem').write_text('synthetic-key')
    ca = base64.b64encode(b'synthetic-ca').decode()
    cert = base64.b64encode(b'synthetic-cert').decode()
    config = kubeconfig(
        {'tokenFile': 'token', 'client-certificate-data': cert, 'client-key': 'key.pem'},
        **{'certificate-authority': 'missing-ca', 'certificate-authority-data': ca, 'tls-server-name': 'api.test'},
    )
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.safe_dump(config))
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig_path=path) as client:
        client.list('pods')
        settings = http.created_clients[0].instance
        assert Path(settings['tls_ca_cert']).read_bytes() == b'synthetic-ca'
        assert Path(settings['tls_cert']).read_bytes() == b'synthetic-cert'
        assert settings['tls_private_key'] == str(tmp_path / 'key.pem')
        assert 'tls_server_name' not in settings
        assert settings['tls_verify'] is True
    assert http.requests[0].options['headers']['Authorization'] == 'Bearer file-token'
    assert not Path(settings['tls_cert']).exists()


def test_split_kubeconfig_loads_and_tracks_client_tls_files_relative_to_cluster(http, tmp_path):
    cluster_dir = tmp_path / 'cluster'
    user_dir = tmp_path / 'user'
    for folder in (cluster_dir, user_dir):
        folder.mkdir()
        (folder / 'client.crt').write_text(f'{folder.name}-cert')
        (folder / 'client.key').write_text(f'{folder.name}-key')
    (user_dir / 'token').write_text('user-token')
    cluster_config = kubeconfig()
    del cluster_config['users']
    cluster_file = cluster_dir / 'config.yaml'
    cluster_file.write_text(yaml.safe_dump(cluster_config))
    user_file = user_dir / 'users.yaml'
    user = {'client-certificate': 'client.crt', 'client-key': 'client.key', 'tokenFile': 'token'}
    user_file.write_text(yaml.safe_dump({'users': [{'name': 'account', 'user': user}]}))
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig_path=f'{cluster_file}{os.pathsep}{user_file}') as client:
        client.list('pods')
        settings = http.created_clients[0].instance
        assert Path(settings['tls_cert']) == cluster_dir / 'client.crt'
        assert Path(settings['tls_private_key']) == cluster_dir / 'client.key'
        (user_dir / 'client.key').write_text('ignored-different-user-key')
        client.list('pods')
        assert len(http.created_clients) == 1
        (cluster_dir / 'client.key').write_text('rotated-cluster-key')
        client.list('pods')
        assert len(http.created_clients) == 2
        (cluster_dir / 'client.key').unlink()
        with pytest.raises(KubernetesConfigError, match='TLS file'):
            client.list('pods')
    assert [request.options['headers']['Authorization'] for request in http.requests] == ['Bearer user-token'] * 3


def test_in_cluster_token_rotates_and_ipv6_host_is_bracketed(http, monkeypatch, tmp_path):
    monkeypatch.setattr(kube_client, 'SERVICE_ACCOUNT_DIR', tmp_path)
    monkeypatch.setenv('KUBERNETES_SERVICE_HOST', 'fd00::1')
    monkeypatch.setenv('KUBERNETES_SERVICE_PORT', '443')
    token = tmp_path / 'token'
    token.write_text('old')
    ca = tmp_path / 'ca.crt'
    ca.write_text('synthetic-ca')
    http.register_response('GET', 'https://[fd00::1]:443/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient() as client:
        client.list('pods')
        token.write_text('rotated')
        client.list('pods')
    assert [r.options['headers']['Authorization'] for r in http.requests] == ['Bearer old', 'Bearer rotated']
    assert http.created_clients[0].instance['tls_ca_cert'] == str(ca)


@pytest.mark.parametrize(
    'user, expected',
    [
        (
            {'auth-provider': {'name': 'gcp', 'config': {'access-token': 'provider'}}, 'token': 'inline'},
            'Bearer provider',
        ),
        ({'username': 'u', 'password': 'p'}, 'Basic dTpw'),
        ({}, None),
    ],
)
def test_authentication_precedence(http, user, expected):
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=kubeconfig(user)) as client:
        client.list('pods')
    assert http.requests[0].options['headers'].get('Authorization') == expected


@pytest.mark.parametrize('inline, expected', [('inline', 'Bearer inline'), ('', 'Basic dTpw')])
def test_inline_token_key_takes_precedence_over_a_valid_token_file(http, tmp_path, inline, expected):
    token_file = tmp_path / 'token'
    token_file.write_text('distinct-synthetic-file-token')
    user = {'token': inline, 'tokenFile': str(token_file), 'username': 'u', 'password': 'p'}
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=kubeconfig(user)) as client:
        client.list('pods')
    assert http.requests[0].options['headers']['Authorization'] == expected


@pytest.mark.parametrize('frozen', [False, True], ids=['mutable', 'immutable'])
def test_exec_expiry_and_cluster_info(http, tmp_path, frozen):
    counter = tmp_path / 'counter'
    program = """
import json, os, sys
from pathlib import Path
info = json.loads(os.environ['KUBERNETES_EXEC_INFO'])
assert info['spec']['cluster']['config'] == {'key': 'value'}
assert info['spec']['cluster']['certificate-authority-data'] == 'Y2E='
assert info['spec']['interactive'] is False
assert os.environ['TEST_KUBE_ENV'] == 'plugin-value'
p = Path(sys.argv[1]); n = int(p.read_text()) + 1 if p.exists() else 1; p.write_text(str(n))
status = {'token': f'token-{n}', 'expirationTimestamp': '2000-01-01T00:00:00Z' if n == 1 else '2099-01-01T00:00:00Z'}
print(json.dumps({'apiVersion': info['apiVersion'], 'kind': 'ExecCredential', 'status': status}))
"""
    exec_config = {
        'apiVersion': 'client.authentication.k8s.io/v1',
        'command': sys.executable,
        'args': ['-c', program, str(counter)],
        'env': [{'name': 'TEST_KUBE_ENV', 'value': 'plugin-value'}],
        'interactiveMode': 'Never',
        'provideClusterInfo': True,
    }
    config = kubeconfig(
        {'exec': exec_config, 'username': 'u', 'password': 'p'},
        extensions=[{'name': 'client.authentication.k8s.io/exec', 'extension': {'key': 'value'}}],
        **{'certificate-authority-data': 'Y2E='},
    )
    if frozen:
        config = make_immutable(config)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=config) as client:
        for _ in range(3):
            client.list('pods')
    assert [r.options['headers']['Authorization'] for r in http.requests] == [
        'Bearer token-1',
        'Bearer token-2',
        'Bearer token-2',
    ]
    assert 'config' not in config['clusters'][0]['cluster']


def test_exec_credential_is_reused_until_actual_expiry(http, monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr('time.time', lambda: now)
    version = 'client.authentication.k8s.io/v1'
    credentials = iter([('short', '2026-01-01T00:02:00Z'), ('renewed', '2099-01-01T00:00:00Z')])

    def run(args, **kwargs):
        token, expires = next(credentials)
        result = {
            'kind': 'ExecCredential',
            'apiVersion': version,
            'status': {'token': token, 'expirationTimestamp': expires},
        }
        return subprocess.CompletedProcess(args, 0, json.dumps(result))

    monkeypatch.setattr(subprocess, 'run', run)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    config = kubeconfig({'exec': {'command': 'fake', 'apiVersion': version}})
    with KubernetesClient(kubeconfig=config) as client:
        client.list('pods')
        now += 60
        client.list('pods')
        now += 61
        client.list('pods')
    assert [r.options['headers']['Authorization'] for r in http.requests] == [
        'Bearer short',
        'Bearer short',
        'Bearer renewed',
    ]


def test_unauthorized_exec_token_is_refreshed_on_next_request(http, monkeypatch):
    version = 'client.authentication.k8s.io/v1'
    tokens = iter(['rejected', 'renewed'])

    def run(args, **kwargs):
        result = {'kind': 'ExecCredential', 'apiVersion': version, 'status': {'token': next(tokens)}}
        return subprocess.CompletedProcess(args, 0, json.dumps(result))

    monkeypatch.setattr(subprocess, 'run', run)
    url = SERVER + '/api/v1/pods'
    http.register_response('GET', url, FakeHTTPResponse(status_code=401), once=True)
    http.register_response('GET', url, FakeHTTPResponse(json_result={'items': []}))
    config = kubeconfig({'exec': {'command': 'fake', 'apiVersion': version}})
    with KubernetesClient(kubeconfig=config) as client:
        with pytest.raises(HTTPClientStatusError) as exc:
            client.list('pods')
        assert exc.value.response.status_code == 401
        assert len(http.requests) == 1
        assert client.list('pods') == []
    assert [request.options['headers']['Authorization'] for request in http.requests] == [
        'Bearer rejected',
        'Bearer renewed',
    ]


def test_exec_plugin_receives_raw_cluster_ca_path_while_api_uses_file(http, tmp_path, monkeypatch):
    version = 'client.authentication.k8s.io/v1'
    cluster_dir = tmp_path / 'cluster'
    cluster_dir.mkdir()
    (cluster_dir / 'ca.pem').write_bytes(b'test-ca')
    config = kubeconfig(**{'certificate-authority': 'ca.pem'})
    config['users'] = []
    cluster_config = cluster_dir / 'config.yaml'
    cluster_config.write_text(yaml.safe_dump(config))
    user_config = tmp_path / 'users.yaml'
    exec_config = {'command': 'fake', 'apiVersion': version, 'provideClusterInfo': True}
    user_config.write_text(yaml.safe_dump({'users': [{'name': 'account', 'user': {'exec': exec_config}}]}))
    received = []

    def run(args, *, env, **kwargs):
        received.append(json.loads(env['KUBERNETES_EXEC_INFO'])['spec']['cluster'])
        result = {'kind': 'ExecCredential', 'apiVersion': version, 'status': {'token': 'from-plugin'}}
        return subprocess.CompletedProcess(args, 0, json.dumps(result))

    monkeypatch.setattr(subprocess, 'run', run)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig_path=f'{cluster_config}{os.pathsep}{user_config}') as client:
        client.list('pods')
    (cluster,) = received
    assert cluster == config['clusters'][0]['cluster']
    assert http.created_clients[0].instance['tls_ca_cert'] == str(cluster_dir / 'ca.pem')


@pytest.mark.parametrize(
    'command, relative_parts',
    [
        ('./bin/plugin.exe', ('bin', 'plugin.exe')),
        (r'bin\plugin.exe', ('bin', 'plugin.exe')),
        ('./plugin.exe', ('plugin.exe',)),
        ('plugin.exe', None),
        (r'C:\bin\plugin.exe', None),
        (r'C:bin\plugin.exe', None),
        (r'\bin\plugin.exe', None),
    ],
)
def test_windows_exec_resolves_only_explicit_relative_paths_against_cluster_file(
    http,
    tmp_path,
    monkeypatch,
    command,
    relative_parts,
):
    monkeypatch.setattr(kube_client, 'sys', SimpleNamespace(platform='win32'))
    cluster_dir = tmp_path / 'cluster'
    cluster_dir.mkdir()
    monkeypatch.chdir(tmp_path)
    cluster_file = cluster_dir / 'cluster.yaml'
    config = kubeconfig()
    del config['users']
    cluster_file.write_text(yaml.safe_dump(config))
    user_file = tmp_path / 'users.yaml'
    version = 'client.authentication.k8s.io/v1'
    plugin_args = ['--option', 'literal argument']
    user = {'exec': {'apiVersion': version, 'command': command, 'args': plugin_args}}
    user_file.write_text(yaml.safe_dump({'users': [{'name': 'account', 'user': user}]}))
    commands = []

    def run(args, *, cwd, **kwargs):
        commands.append((args, cwd, kwargs.get('shell', False)))
        payload = {'kind': 'ExecCredential', 'apiVersion': version, 'status': {'token': 'plugin-token'}}
        return subprocess.CompletedProcess(args, 0, json.dumps(payload))

    monkeypatch.setattr(subprocess, 'run', run)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig_path=f'{cluster_file}{os.pathsep}{user_file}') as client:
        client.list('pods')
    expected = command if relative_parts is None else str(cluster_dir.joinpath(*relative_parts))
    assert commands == [([expected, *plugin_args], cluster_dir, False)]
    assert http.requests[0].options['headers']['Authorization'] == 'Bearer plugin-token'


def test_exec_failure_does_not_log_command_or_output(http, caplog):
    config = kubeconfig(
        {
            'exec': {
                'apiVersion': 'client.authentication.k8s.io/v1',
                'command': sys.executable,
                'args': ['-c', "import sys; sys.stderr.write('synthetic-secret'); sys.exit(1)"],
            },
            'username': 'u',
            'password': 'p',
        }
    )
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with caplog.at_level(logging.WARNING), KubernetesClient(kubeconfig=config) as client:
        client.list('pods')
    assert 'exec' in caplog.text
    assert 'synthetic-secret' not in caplog.text
    assert http.requests[0].options['headers']['Authorization'] == 'Basic dTpw'


def test_exec_client_certificate_rotates(http, monkeypatch, mocker):
    mocker.patch('ssl.SSLContext.load_cert_chain')
    outputs = iter(
        [
            ('cert-1', 'key-1', '2000-01-01T00:00:00Z'),
            ('cert-2', 'key-2', '2099-01-01T00:00:00Z'),
        ]
    )

    def run(args, **kwargs):
        cert, key, expiry = next(outputs)
        return subprocess.CompletedProcess(
            args,
            0,
            json.dumps(
                {
                    'kind': 'ExecCredential',
                    'apiVersion': 'client.authentication.k8s.io/v1',
                    'status': {'clientCertificateData': cert, 'clientKeyData': key, 'expirationTimestamp': expiry},
                }
            ),
        )

    monkeypatch.setattr(subprocess, 'run', run)
    config = kubeconfig({'exec': {'command': 'fake', 'apiVersion': 'client.authentication.k8s.io/v1'}})
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=config) as client:
        for cert, key in [('cert-1', 'key-1'), ('cert-2', 'key-2')]:
            client.list('pods')
            settings = http.created_clients[-1].instance
            assert Path(settings['tls_cert']).read_text() == cert
            assert Path(settings['tls_private_key']).read_text() == key
    assert len(http.created_clients) == 2
    assert all('Authorization' not in r.options['headers'] for r in http.requests)


def jwt(expiry):
    payload = base64.urlsafe_b64encode(json.dumps({'exp': expiry}).encode()).rstrip(b'=').decode()
    return f'e30.{payload}.signature'


@pytest.mark.parametrize('from_file', [False, True], ids=['inline', 'file'])
@pytest.mark.parametrize(
    'provider_config',
    [
        {},
        None,
        {'id-token': None},
        {
            'idp-issuer-url': OIDC_ISSUER,
            'client-id': 'test-client',
            'client-secret': 'test-secret',
            'refresh-token': 'test-refresh',
        },
    ],
    ids=['empty-config', 'null-config', 'null-token', 'missing-token-with-refresh-credentials'],
)
def test_oidc_config_missing_id_token_fails_before_request(http, tmp_path, from_file, provider_config):
    config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider_config}})
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    if from_file:
        path = tmp_path / 'kubeconfig.yaml'
        path.write_text(yaml.safe_dump(config))
        client = KubernetesClient(kubeconfig_path=path)
    else:
        client = KubernetesClient(kubeconfig=config)
    with client, pytest.raises(KubernetesConfigError, match=r'^Kubernetes OIDC config requires an id-token$'):
        client.list('pods')
    assert not http.requests


@pytest.mark.parametrize('provider', [{}, {'config': {'id-token': 'eyJhbGciOiJ'}}], ids=['absent-config', 'truncated'])
def test_oidc_falls_back_without_config_or_with_truncated_token(http, provider):
    config = kubeconfig({'auth-provider': {'name': 'oidc', **provider}, 'token': 'fallback-token'})
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=config) as client:
        client.list('pods')
    (request,) = http.requests
    assert request.options['headers']['Authorization'] == 'Bearer fallback-token'


def test_oidc_refresh_discovers_endpoint_and_keeps_rotated_refresh_token(http, monkeypatch):
    now = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    initial_token, short_token = jwt(now + 30), jwt(now + 270)
    monkeypatch.setattr('time.time', lambda: now)
    endpoint = 'https://tokens.example.test/token/'
    monkeypatch.setenv('https_proxy', 'http://proxy.example.test:8080')
    monkeypatch.setenv('no_proxy', 'issuer.example.test:443')
    http.register_response(
        'GET',
        OIDC_ISSUER + '/.well-known/openid-configuration',
        FakeHTTPResponse(json_result={'token_endpoint': endpoint, 'issuer': OIDC_ISSUER}),
    )
    http.register_response(
        'POST', endpoint, FakeHTTPResponse(json_result={'id_token': short_token, 'refresh_token': 'rotated'}), once=True
    )
    http.register_response('POST', endpoint, FakeHTTPResponse(json_result={'id_token': jwt(4070908800)}), once=True)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    config = {
        'id-token': initial_token,
        'refresh-token': 'old',
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'u+:% q',
        'client-secret': 'p+%2F:é',
    }
    with KubernetesClient(kubeconfig=kubeconfig({'auth-provider': {'name': 'oidc', 'config': config}})) as client:
        client.list('pods')
        now += 30
        client.list('pods')
        client.list('pods')
        now += 240
        client.list('pods')
    discoveries = [r for r in http.requests if r.url.startswith(OIDC_ISSUER)]
    assert [r.options['proxies'] for r in discoveries] == [{}, {}]
    posts = [r for r in http.requests if r.method == 'POST']
    assert all(r.options['proxies']['https'] == 'http://proxy.example.test:8080' for r in posts)
    assert [r.options['data']['refresh_token'] for r in posts] == ['old', 'rotated']
    assert [base64.b64decode(r.options['headers']['Authorization'].removeprefix('Basic ')) for r in posts] == [
        b'u%2B%3A%25+q:p%2B%252F%3A%C3%A9'
    ] * 2
    api = [r for r in http.requests if r.url.startswith(SERVER)]
    assert [r.options['headers']['Authorization'] for r in api] == [
        f'Bearer {initial_token}',
        f'Bearer {short_token}',
        f'Bearer {short_token}',
        f'Bearer {jwt(4070908800)}',
    ]
    assert config['refresh-token'] == 'old'


@pytest.mark.parametrize('discovered_issuer', [{}, {'issuer': 'https://different.example.test'}])
def test_oidc_rejects_missing_or_mismatched_discovery_issuer(http, discovered_issuer):
    discovery = {'token_endpoint': 'https://tokens.example.test/token', **discovered_issuer}
    url = OIDC_ISSUER + '/.well-known/openid-configuration'
    http.register_response('GET', url, FakeHTTPResponse(json_result=discovery))
    provider = {
        'id-token': jwt(0),
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'id',
        'client-secret': 'test',
        'refresh-token': 'synthetic',
    }
    config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})
    with KubernetesClient(kubeconfig=config) as client, pytest.raises(KubernetesConfigError, match='oidc credentials'):
        client.list('pods')
    assert [request.url for request in http.requests] == [url]


@pytest.mark.parametrize('client_auth', [{}, {'client-secret': None}], ids=['omitted', 'unset'])
def test_oidc_requires_secret_for_renewal_but_not_for_usable_token(http, monkeypatch, client_auth):
    now = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    monkeypatch.setattr('time.time', lambda: now)
    api_url = SERVER + '/api/v1/pods'
    http.register_response('GET', api_url, FakeHTTPResponse(json_result={'items': []}))
    token = jwt(now + 60)
    provider = {
        'id-token': token,
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'id',
        'refresh-token': 'test-only',
        **client_auth,
    }
    config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})
    with KubernetesClient(kubeconfig=config) as client:
        client.list('pods')
        now += 60
        with pytest.raises(KubernetesConfigError, match='oidc'):
            client.list('pods')
    (request,) = http.requests
    assert request.url == api_url
    assert request.options['headers']['Authorization'] == f'Bearer {token}'


def test_oidc_refresh_with_explicit_empty_secret_uses_basic(http):
    endpoint = OIDC_ISSUER + '/token'
    discovery = {'issuer': OIDC_ISSUER, 'token_endpoint': endpoint}
    http.register_response(
        'GET', OIDC_ISSUER + '/.well-known/openid-configuration', FakeHTTPResponse(json_result=discovery)
    )
    http.register_response('POST', endpoint, FakeHTTPResponse(json_result={'id_token': jwt(4070908800)}), once=True)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    provider = {
        'id-token': jwt(0),
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'id+%',
        'refresh-token': 'synthetic',
        'client-secret': '',
    }
    config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})
    with KubernetesClient(kubeconfig=config) as client:
        assert client.list('pods') == []
    _, exchange, _ = http.requests
    assert exchange.options['data'] == {'grant_type': 'refresh_token', 'refresh_token': 'synthetic'}
    expected = base64.b64encode(b'id%2B%25:').decode('ascii')
    assert exchange.options['headers']['Authorization'] == f'Basic {expected}'


@pytest.mark.parametrize('ca_source', ['missing', 'file', 'directory', 'inline', 'system'])
def test_oidc_discovery_uses_only_the_selected_issuer_ca(http, tmp_path, ca_source):
    cluster_dir = tmp_path / 'cluster'
    user_dir = tmp_path / 'user'
    cluster_dir.mkdir()
    user_dir.mkdir()
    cluster_file = cluster_dir / 'config.yaml'
    config = kubeconfig()
    del config['users']
    cluster_file.write_text(yaml.safe_dump(config))
    provider = {
        'id-token': jwt(0),
        'refresh-token': 'synthetic-secret',
        'client-id': 'test-id',
        'client-secret': 'test-secret',
        'idp-issuer-url': OIDC_ISSUER,
    }
    ca_name = 'private-issuer-ca'
    ca = user_dir / ca_name
    if ca_source != 'system':
        provider['idp-certificate-authority'] = ca_name
    if ca_source == 'file':
        ca.write_bytes(b'synthetic-file-ca')
    elif ca_source == 'directory':
        ca.mkdir()
    elif ca_source == 'inline':
        provider['idp-certificate-authority-data'] = base64.b64encode(b'synthetic-inline-ca').decode()
    user_file = user_dir / 'users.yaml'
    user_file.write_text(
        yaml.safe_dump(
            {'users': [{'name': 'account', 'user': {'auth-provider': {'name': 'oidc', 'config': provider}}}]}
        )
    )
    path = f'{cluster_file}{os.pathsep}{user_file}'
    endpoint = OIDC_ISSUER + '/token'
    http.register_response(
        'GET',
        OIDC_ISSUER + '/.well-known/openid-configuration',
        FakeHTTPResponse(json_result={'token_endpoint': endpoint, 'issuer': OIDC_ISSUER}),
    )
    http.register_response('POST', endpoint, FakeHTTPResponse(json_result={'id_token': jwt(4070908800)}), once=True)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig_path=path) as client:
        if ca_source == 'missing':
            with pytest.raises(KubernetesConfigError, match='^Configured Kubernetes OIDC CA does not exist$') as exc:
                client.list('pods')
            assert ca_name not in str(exc.value)
            assert not http.requests
            return
        assert client.list('pods') == []
    issuer_http, api_http = [request.instance for request in http.created_clients]
    if ca_source == 'system':
        assert issuer_http.get('tls_ca_cert') is None
    elif ca_source == 'inline':
        assert Path(issuer_http['tls_ca_cert']).name == 'ca.crt'
    else:
        assert issuer_http['tls_ca_cert'] == str(ca)
    assert api_http.get('tls_ca_cert') is None


def test_oidc_untrusted_discovery_stops_before_token_exchange(http):
    discovery_url = OIDC_ISSUER + '/.well-known/openid-configuration'
    http.register_response('GET', discovery_url, HTTPClientSSLError('untrusted issuer'))
    provider = {
        'id-token': jwt(0),
        'refresh-token': 'old',
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'u',
        'client-secret': 'p',
    }
    config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}}, **{'insecure-skip-tls-verify': True})
    with KubernetesClient(kubeconfig=config) as client, pytest.raises(KubernetesConfigError, match='oidc credentials'):
        client.list('pods')
    (request,) = http.requests
    assert request.url == discovery_url
    assert not request.options.get('headers')
    assert http.created_clients[0].instance.get('tls_verify', True)


@pytest.mark.parametrize('split', [False, True], ids=['single-file', 'split-files'])
@pytest.mark.parametrize('during_refresh', [False, True], ids=['before-adoption', 'before-write-back'])
def test_file_oidc_rejects_changed_cluster_binding(http, tmp_path, split, during_refresh):
    provider = {
        'id-token': jwt(0),
        'refresh-token': 'old',
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'test-client',
        'client-secret': 'test-secret',
    }
    config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})
    cluster_file = tmp_path / 'config.yaml'
    user_file = cluster_file
    path = str(cluster_file)
    if split:
        user_file = tmp_path / 'users.yaml'
        user_file.write_text(yaml.safe_dump({'users': config.pop('users')}))
        path += f'{os.pathsep}{user_file}'
    cluster_file.write_text(yaml.safe_dump(config))
    discovery_url = OIDC_ISSUER + '/.well-known/openid-configuration'
    token_url = OIDC_ISSUER + '/token'
    expected_requests = []
    with KubernetesClient(kubeconfig_path=path) as client:
        if during_refresh:
            http.register_response(
                'GET', discovery_url, FakeHTTPResponse(json_result={'issuer': OIDC_ISSUER, 'token_endpoint': token_url})
            )
            reply = FakeHTTPResponse(json_result={'id_token': jwt(4070908800), 'refresh_token': 'new'})
            decode = reply.json

            def change_trust():
                config['clusters'][0]['cluster']['tls-server-name'] = 'other.example.test'
                cluster_file.write_text(yaml.safe_dump(config))
                return decode()

            reply.json = change_trust
            http.register_response('POST', token_url, reply)
            expected_requests = [discovery_url, token_url]
        else:
            config['clusters'][0]['cluster']['server'] = 'https://other.example.test'
            provider['id-token'] = jwt(4070908800)
            if split:
                users = yaml.safe_load(user_file.read_bytes())
                users['users'][0]['user']['auth-provider']['config'] = provider
                user_file.write_text(yaml.safe_dump(users))
            cluster_file.write_text(yaml.safe_dump(config))
        with pytest.raises(KubernetesConfigError, match=r'^Kubeconfig cluster binding changed or cannot be verified$'):
            client.list('pods')
    assert [r.url for r in http.requests] == expected_requests
    assert yaml.safe_load(user_file.read_bytes())['users'][0]['user']['auth-provider']['config'] == provider


@pytest.mark.parametrize(
    'mode',
    [
        'restart',
        'shared',
        'failed-write',
        'concurrent-write',
        'unrelated-edit',
        pytest.param(
            'replaced-file', marks=pytest.mark.skipif(os.name == 'nt', reason='Windows denies replacing open files')
        ),
    ],
)
def test_oidc_refresh_writes_selected_user_for_next_client(http, tmp_path, monkeypatch, caplog, mode):
    endpoint = OIDC_ISSUER + '/token'
    http.register_response(
        'GET',
        OIDC_ISSUER + '/.well-known/openid-configuration',
        FakeHTTPResponse(json_result={'token_endpoint': endpoint, 'issuer': OIDC_ISSUER}),
    )
    first_expiry = 4070908800 if mode == 'unrelated-edit' else 1
    first_response = FakeHTTPResponse(json_result={'id_token': jwt(first_expiry), 'refresh_token': 'rotated'})
    http.register_response('POST', endpoint, first_response, once=True)
    http.register_response('POST', endpoint, FakeHTTPResponse(json_result={'id_token': jwt(4070908800)}), once=True)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    provider = {
        'id-token': jwt(0),
        'refresh-token': 'old',
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'u',
        'client-secret': 'p',
    }
    config_file = tmp_path / 'config.yaml'
    config = kubeconfig()
    del config['users']
    config_file.write_text(yaml.safe_dump(config))
    users_file = tmp_path / 'users.yaml'
    users_file.write_text(
        yaml.safe_dump(
            {
                'users': [
                    {
                        'name': 'account',
                        'user': {'auth-provider': {'name': 'oidc', 'config': provider}, 'token': 'fallback'},
                    },
                    {'name': 'unrelated', 'user': {'token': 'another-token'}},
                ]
            }
        )
    )
    path = f'{config_file}{os.pathsep}{users_file}'
    users_file.chmod(0o640)
    initial_stat = users_file.stat()
    expected = {**provider, 'refresh-token': 'rotated', 'id-token': jwt(4070908800)}
    conflict = mode in ('concurrent-write', 'replaced-file')
    if conflict or mode == 'unrelated-edit':
        original_json = first_response.json

        def competing_write():
            competing_config = yaml.safe_load(users_file.read_bytes())
            if mode == 'unrelated-edit':
                competing_config['users'][1]['user']['token'] = 'updated-by-editor'
                config['contexts'][1]['context']['namespace'] = 'updated-by-editor'
                config_file.write_text(yaml.safe_dump(config))
            else:
                competing_config['users'][0]['user']['auth-provider']['config'] = expected
            if mode == 'replaced-file':
                replacement = tmp_path / 'replacement.yaml'
                replacement.write_text(yaml.safe_dump(competing_config), encoding='utf-8')
                replacement.replace(users_file)
            else:
                users_file.write_text(yaml.safe_dump(competing_config), encoding='utf-8')
            return original_json()

        monkeypatch.setattr(first_response, 'json', competing_write)
    elif mode == 'failed-write':

        def write_fails(*args):
            raise OSError(errno.EACCES, 'test-only error detail')

        monkeypatch.setattr(kube_client.LegacyAuth, '_write_config', write_fails)
    with KubernetesClient(kubeconfig_path=path) as first_client:
        if mode == 'shared':
            with KubernetesClient(kubeconfig_path=path) as second_client:
                first_client.list('pods')
                second_client.list('pods')
        elif mode == 'failed-write':
            first_client.list('pods')
            first_client.list('pods')
        elif conflict:
            with pytest.raises(KubernetesConfigError, match='oidc credentials'):
                first_client.list('pods')
            first_client.list('pods')
        else:
            first_client.list('pods')
            with KubernetesClient(kubeconfig_path=path) as second_client:
                second_client.list('pods')
    assert [r.options['data']['refresh_token'] for r in http.requests if r.method == 'POST'] == (
        ['old'] if conflict or mode == 'unrelated-edit' else ['old', 'rotated']
    )
    assert yaml.safe_load(config_file.read_text()) == config
    first, second = yaml.safe_load(users_file.read_text())['users']
    if mode == 'failed-write':
        assert 'Could not persist refreshed Kubernetes oidc credentials' in caplog.text
        assert 'test-only error detail' not in caplog.text
        assert first['user']['auth-provider']['config'] == provider
        assert [r.options['headers']['Authorization'] for r in http.requests if r.url.startswith(SERVER)] == [
            f'Bearer {jwt(1)}',
            f'Bearer {jwt(4070908800)}',
        ]
        return
    assert first['user']['auth-provider']['config'] == expected
    if mode != 'replaced-file':
        assert os.path.samestat(initial_stat, users_file.stat())
        assert users_file.stat().st_mode == initial_stat.st_mode
    assert first['user']['token'] == 'fallback'
    other_token = 'updated-by-editor' if mode == 'unrelated-edit' else 'another-token'
    assert second == {'name': 'unrelated', 'user': {'token': other_token}}


@pytest.mark.parametrize(
    'can_restore, external_edit',
    [(True, False), (False, False), (True, True)],
    ids=['restored', 'unrecoverable', 'preserve-unrelated-edit'],
)
def test_kubeconfig_short_write_recovery(http, tmp_path, monkeypatch, caplog, can_restore, external_edit):
    endpoint = OIDC_ISSUER + '/token'
    discovery = {'issuer': OIDC_ISSUER, 'token_endpoint': endpoint}
    http.register_response(
        'GET', OIDC_ISSUER + '/.well-known/openid-configuration', FakeHTTPResponse(json_result=discovery)
    )
    rotated_token = jwt(4070908800) + 'more-data-than-the-original-token'
    token_response = FakeHTTPResponse(json_result={'id_token': rotated_token})
    http.register_response('POST', endpoint, token_response, once=True)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    provider = {
        'id-token': jwt(0),
        'refresh-token': 'original',
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'id',
        'client-secret': 'test',
    }
    path = tmp_path / 'config.yaml'
    original = yaml.safe_dump(kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})).encode()
    path.write_bytes(original)
    if external_edit:
        original = original + b'editor-preference: preserved\n'
        original_json = token_response.json

        def edit_during_exchange():
            path.write_bytes(original)
            return original_json()

        monkeypatch.setattr(token_response, 'json', edit_during_exchange)
    real_open = Path.open
    attempted = False
    damaged = b''

    def open_config(self, mode='r', *args, **kwargs):
        stream = real_open(self, mode, *args, **kwargs)
        if self != path or mode != 'r+b':
            return stream
        wrapper = MagicMock(wraps=stream)
        wrapper.__exit__.side_effect = stream.__exit__

        def write(payload):
            nonlocal attempted, damaged
            if not attempted:
                attempted = True
                count = stream.write(payload[:-1])
                damaged = path.read_bytes()
                return count
            if not can_restore:
                raise OSError(errno.EIO, 'test-only rollback details')
            return stream.write(payload)

        wrapper.write.side_effect = write
        return wrapper

    monkeypatch.setattr(Path, 'open', open_config)
    with KubernetesClient(kubeconfig_path=path) as client:
        assert client.list('pods') == []
        assert client.list('pods') == []
    assert len(damaged) > len(original)
    assert [r.options['headers']['Authorization'] for r in http.requests if r.url.startswith(SERVER)] == [
        f'Bearer {rotated_token}',
        f'Bearer {rotated_token}',
    ]
    assert 'Could not persist refreshed Kubernetes oidc credentials' in caplog.text
    assert ('Could not restore Kubernetes kubeconfig after failed write' in caplog.text) is not can_restore
    assert 'test-only rollback details' not in caplog.text
    assert rotated_token not in caplog.text
    assert path.read_bytes() == (original if can_restore else damaged)


def test_read_only_kubeconfig_waits_for_a_complete_snapshot(http, tmp_path, monkeypatch):
    endpoint = OIDC_ISSUER + '/token'
    discovery = {'issuer': OIDC_ISSUER, 'token_endpoint': endpoint}
    http.register_response(
        'GET', OIDC_ISSUER + '/.well-known/openid-configuration', FakeHTTPResponse(json_result=discovery)
    )
    new_token = jwt(4070908800)
    http.register_response('POST', endpoint, FakeHTTPResponse(json_result={'id_token': new_token}), once=True)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    provider = {
        'id-token': jwt(0),
        'refresh-token': 'old',
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'id',
        'client-secret': 'test',
    }
    path = tmp_path / 'config.yaml'
    config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})
    path.write_text(yaml.safe_dump(config))

    partial_write, finish_write, reader_opened, reader_done = (Event() for _ in range(4))
    reader_thread = None
    real_open = Path.open

    def open_config(self, mode='r', *args, **kwargs):
        if self != path:
            return real_open(self, mode, *args, **kwargs)
        is_reader = current_thread() is reader_thread
        if is_reader and mode == 'r+b':
            raise PermissionError(errno.EACCES, 'synthetic read-only access')
        stream = real_open(self, mode, *args, **kwargs)
        if is_reader:
            reader_opened.set()
            return stream
        if mode != 'r+b':
            return stream
        wrapper = MagicMock(wraps=stream)
        wrapper.__exit__.side_effect = stream.__exit__

        def pause_after_partial_write(payload):
            written = stream.write(payload[:7])
            stream.truncate()
            partial_write.set()
            assert finish_write.wait(5), 'test did not release the writer'
            return written + stream.write(payload[written:])

        wrapper.write.side_effect = pause_after_partial_write
        return wrapper

    def read_snap():
        nonlocal reader_thread
        reader_thread = current_thread()
        try:
            with KubernetesClient(kubeconfig_path=path) as reader:
                return reader.list('pods')
        finally:
            reader_done.set()

    monkeypatch.setattr(Path, 'open', open_config)
    with KubernetesClient(kubeconfig_path=path) as writer, ThreadPoolExecutor(max_workers=2) as pool:
        writing = pool.submit(writer.list, 'pods')
        try:
            assert partial_write.wait(5)
            reading = pool.submit(read_snap)
            assert reader_opened.wait(5)
            read_mid_write = reader_done.wait(0.3)
        finally:
            finish_write.set()
        assert not read_mid_write
        assert writing.result(timeout=5) == reading.result(timeout=5) == []
    assert [r.options['headers']['Authorization'] for r in http.requests if r.url.startswith(SERVER)] == [
        f'Bearer {new_token}',
        f'Bearer {new_token}',
    ]


def test_overlapping_kubeconfigs_wait_for_secondary_writer(http, tmp_path, monkeypatch):
    writer_path, reader_path = tmp_path / 'writer.yaml', tmp_path / 'reader.yaml'
    for path in (writer_path, reader_path):
        issuer = f'{OIDC_ISSUER}/{path.stem}'
        provider = {
            'id-token': jwt(0),
            'refresh-token': 'old',
            'idp-issuer-url': issuer,
            'client-id': path.stem,
            'client-secret': 'test',
        }
        config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})
        config['users'][0]['name'] = path.stem
        context = config['contexts'][-1]
        context['name'] = config['current-context'] = path.stem
        context['context']['user'] = path.stem
        path.write_text(yaml.safe_dump(config))
        token_url = issuer + '/token'
        http.register_response(
            'GET',
            issuer + '/.well-known/openid-configuration',
            FakeHTTPResponse(json_result={'issuer': issuer, 'token_endpoint': token_url}),
        )
        http.register_response(
            'POST', token_url, FakeHTTPResponse(json_result={'id_token': jwt(4070908800), 'refresh_token': path.stem})
        )
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    alias = tmp_path / 'writer-alias.yaml'
    alias.hardlink_to(writer_path)
    writer_config = os.pathsep.join(map(str, (reader_path, writer_path, alias)))
    reader_config = os.pathsep.join(map(str, (writer_path, reader_path)))
    partial_write, finish_write, reader_opened = (Event() for _ in range(3))
    reader_thread = None
    real_open = Path.open

    def open_config(path, mode='r', *args, **kwargs):
        stream = real_open(path, mode, *args, **kwargs)
        if path != writer_path:
            return stream
        if current_thread() is reader_thread:
            reader_opened.set()
            return stream
        if mode != 'r+b':
            return stream
        wrapper = MagicMock(wraps=stream)
        wrapper.__exit__.side_effect = stream.__exit__

        def pause_after_partial_write(payload):
            written = stream.write(payload[:7])
            stream.truncate()
            partial_write.set()
            assert finish_write.wait(5), 'test did not release the writer'
            return written + stream.write(payload[written:])

        wrapper.write.side_effect = pause_after_partial_write
        return wrapper

    def collect(reader):
        nonlocal reader_thread
        reader_thread = current_thread()
        return reader.list('pods')

    with (
        KubernetesClient(kubeconfig_path=writer_config) as writer,
        KubernetesClient(kubeconfig_path=reader_config) as reader,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        monkeypatch.setattr(Path, 'open', open_config)
        writing = pool.submit(writer.list, 'pods')
        try:
            assert partial_write.wait(5)
            reading = pool.submit(collect, reader)
            assert reader_opened.wait(5)
            with pytest.raises(TimeoutError):
                reading.result(timeout=0.3)
            assert [r.url for r in http.requests if r.method == 'POST'] == [f'{OIDC_ISSUER}/writer/token']
        finally:
            finish_write.set()
        assert writing.result(timeout=5) == reading.result(timeout=5) == []
    for path in (writer_path, reader_path):
        saved = yaml.safe_load(path.read_bytes())['users'][0]['user']['auth-provider']['config']
        assert saved['refresh-token'] == path.stem


def test_overlapping_refreshes_preserve_both_users(http, tmp_path):
    first_refresh = Event()
    finish_first = Event()
    second_started = Event()
    second_refresh = Event()
    first_url, second_url = OIDC_ISSUER + '/first', OIDC_ISSUER + '/second'
    shared_config = tmp_path / 'users.yaml'
    users = []
    client_paths = []
    for index, issuer in enumerate((first_url, second_url)):
        user = f'user-{index}'
        provider = {
            'id-token': jwt(0),
            'refresh-token': 'old',
            'idp-issuer-url': issuer,
            'client-id': user,
            'client-secret': 'test',
        }
        users.append({'name': user, 'user': {'auth-provider': {'name': 'oidc', 'config': provider}}})
        config = kubeconfig()
        del config['users']
        config['contexts'][-1]['context']['user'] = user
        path = tmp_path / f'{user}.yaml'
        path.write_text(yaml.safe_dump(config))
        client_paths.append(f'{path}{os.pathsep}{shared_config}')
        http.register_response(
            'GET',
            issuer + '/.well-known/openid-configuration',
            FakeHTTPResponse(
                json_result={'issuer': issuer, 'token_endpoint': issuer + '/exchange'},
            ),
        )
    shared_config.write_text(yaml.safe_dump({'users': users}))

    class TokenExchange(FakeHTTPResponse):
        def __init__(self, index):
            super().__init__(json_result={'id_token': jwt(4070908800), 'refresh_token': f'rotated-{index}'})
            self.index = index

        def json(self):
            if self.index == 0:
                first_refresh.set()
                assert finish_first.wait(5), 'test did not release first refresh'
            else:
                second_refresh.set()
            return super().json()

    http.register_response('POST', first_url + '/exchange', TokenExchange(0))
    http.register_response('POST', second_url + '/exchange', TokenExchange(1))
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))

    def collect(client, *, started=None):
        if started is not None:
            started.set()
        return client.list('pods')

    with (
        KubernetesClient(kubeconfig_path=client_paths[0]) as first_client,
        KubernetesClient(kubeconfig_path=client_paths[1]) as second_client,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        first = pool.submit(collect, first_client)
        try:
            assert first_refresh.wait(5)
            second = pool.submit(collect, second_client, started=second_started)
            assert second_started.wait(5)
            exchanges_overlapped = second_refresh.wait(0.3)
        finally:
            finish_first.set()
        assert first.result(timeout=5) == second.result(timeout=5) == []
    assert not exchanges_overlapped
    saved = yaml.safe_load(shared_config.read_text())['users']
    assert [entry['user']['auth-provider']['config']['refresh-token'] for entry in saved] == ['rotated-0', 'rotated-1']


@pytest.mark.parametrize('mode', ['inline', 'writable', 'read-only'])
def test_azure_refreshes_on_expiry(http, monkeypatch, tmp_path, caplog, mode):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr('time.time', lambda: now)
    monkeypatch.setenv('https_proxy', 'http://proxy.example.test:8080')
    monkeypatch.setenv('no_proxy', 'cluster.example.test')
    token_url = 'https://login.microsoftonline.com/test-tenant/oauth2/token'
    updated_expiry = str(int(now) + 3600)
    http.register_response(
        'POST',
        token_url,
        FakeHTTPResponse(
            json_result={
                'access_token': 'new',
                'expires_on': updated_expiry,
                'refresh_token': 'not-persisted',
            }
        ),
    )
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    config = {
        'access-token': 'old',
        'expires-on': '2026-01-01 00:00:20.000000',
        'tenant-id': 'test-tenant',
        'apiserver-id': 'server-id',
        'client-id': 'client-id',
        'refresh-token': 'refresh',
    }
    initial = kubeconfig({'auth-provider': {'name': 'azure', 'config': config}})
    path = tmp_path / 'config.yaml'
    original = yaml.safe_dump(initial).encode()
    kwargs = {'kubeconfig': initial}
    if mode != 'inline':
        path.write_bytes(original)
        kwargs = {'kubeconfig_path': path}
    if mode == 'read-only':
        real_open = Path.open

        def read_only(self, mode='r', *args, **kwargs):
            if self == path and mode == 'r+b':
                raise OSError(errno.EROFS, 'synthetic read-only details')
            return real_open(self, mode, *args, **kwargs)

        monkeypatch.setattr(Path, 'open', read_only)
    with KubernetesClient(**kwargs) as client:
        client.list('pods')
        now += 21
        client.list('pods')
        client.list('pods')
    first, post, second, third = http.requests
    assert post.options['proxies']['https'] == 'http://proxy.example.test:8080'
    assert post.options['data'] == {
        'grant_type': 'refresh_token',
        'refresh_token': 'refresh',
        'resource': 'server-id',
        'client_id': 'client-id',
    }
    assert [r.options['headers']['Authorization'] for r in (first, second, third)] == [
        'Bearer old',
        'Bearer new',
        'Bearer new',
    ]
    if mode == 'writable':
        saved = yaml.safe_load(path.read_bytes())['users'][0]['user']['auth-provider']['config']
        assert saved == {**config, 'access-token': 'new', 'expires-on': updated_expiry}
    elif mode == 'read-only':
        assert path.read_bytes() == original
        assert 'Could not persist refreshed Kubernetes azure credentials' in caplog.text
        assert 'synthetic read-only details' not in caplog.text
        assert 'not-persisted' not in caplog.text


def test_gcp_command_refresh_honors_token_and_expiry_keys(http):
    program = "print('{\"data\": {\"token\": \"refreshed\", \"expiry\": \"2099-01-01T00:00:00Z\"}}')"
    quote_args = subprocess.list2cmdline if sys.platform == 'win32' else shlex.join
    config = {
        'access-token': 'old',
        'expiry': '2000-01-01T00:00:00Z',
        'cmd-path': sys.executable,
        'cmd-args': quote_args(['-c', program]),
        'token-key': '{.data.token}',
        'expiry-key': '{.data.expiry}',
    }
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=kubeconfig({'auth-provider': {'name': 'gcp', 'config': config}})) as client:
        client.list('pods')
    assert http.requests[0].options['headers']['Authorization'] == 'Bearer refreshed'


@pytest.mark.skipif(sys.platform != 'win32', reason='Requires the Windows command-line parser')
@pytest.mark.parametrize('separate_args', [False, True], ids=['combined-cmd-path', 'separate-cmd-args'])
def test_gcp_windows_command_preserves_paths_and_quoted_args(http, monkeypatch, separate_args):
    command = r'C:\Program Files\Cloud SDK\gcloud.exe'
    cmd_args = r'config --credential-file "D:\Service Files\token.json" --config=C:\Agent\gcloud'
    provider = {'cmd-path': f'"{command}" {cmd_args}'}
    if separate_args:
        provider = {'cmd-path': command, 'cmd-args': cmd_args}
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs.get('shell', False)))
        result = {'credential': {'access_token': 'synthetic', 'token_expiry': '2099-01-01T00:00:00Z'}}
        return subprocess.CompletedProcess(args, 0, json.dumps(result))

    monkeypatch.setattr(subprocess, 'run', run)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    config = kubeconfig({'auth-provider': {'name': 'gcp', 'config': provider}})
    with KubernetesClient(kubeconfig=config) as client:
        client.list('pods')
    assert calls == [
        ([command, 'config', '--credential-file', r'D:\Service Files\token.json', r'--config=C:\Agent\gcloud'], False)
    ]
    assert http.requests[0].options['headers']['Authorization'] == 'Bearer synthetic'


def test_gcp_refresh_works_with_a_read_only_kubeconfig(http, monkeypatch, tmp_path, caplog):
    path = tmp_path / 'config.yaml'
    config = {'access-token': 'expired', 'expiry': '2000-01-01T00:00:00Z', 'cmd-path': 'synthetic-gcp'}
    original = yaml.safe_dump(kubeconfig({'auth-provider': {'name': 'gcp', 'config': config}})).encode()
    path.write_bytes(original)
    real_open = Path.open

    def open_config(self, mode='r', *args, **kwargs):
        if self.resolve() == path.resolve() and ('+' in mode or 'w' in mode):
            raise OSError(errno.EROFS, 'test-only details')
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', open_config)
    monkeypatch.setattr(
        subprocess,
        'run',
        lambda args, **kwargs: subprocess.CompletedProcess(
            args,
            0,
            json.dumps(
                {
                    'credential': {'access_token': 'refreshed-secret', 'token_expiry': '2099-01-01T00:00:00Z'},
                }
            ),
        ),
    )
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig_path=path) as client:
        assert client.list('pods') == []
    assert http.requests[0].options['headers']['Authorization'] == 'Bearer refreshed-secret'
    assert path.read_bytes() == original
    assert 'Could not persist refreshed Kubernetes gcp credentials' in caplog.text
    assert 'refreshed-secret' not in caplog.text
    assert 'test-only details' not in caplog.text


def test_gcp_optional_application_default_credentials_use_base_http(http, monkeypatch):
    metadata_url = (
        'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/?recursive=true'
    )
    token_url = 'https://accounts.example.test/token'
    monkeypatch.setenv('https_proxy', 'http://proxy.example.test:8080')
    monkeypatch.setenv('http_proxy', 'http://proxy.example.test:8080')
    monkeypatch.setenv('no_proxy', 'metadata.google.internal')
    http.register_response('GET', metadata_url, FakeHTTPResponse(content=b'{"email":"example"}'))
    http.register_response('POST', token_url, FakeHTTPResponse(content=b'{"access_token":"adc-token"}'))
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))

    class Credentials:
        def refresh(self, request):
            response = request(metadata_url, headers={'Metadata-Flavor': 'Google'})
            assert response.status == 200
            assert json.loads(response.data) == {'email': 'example'}
            self.token = json.loads(request(token_url, method='POST', body=b'synthetic').data)['access_token']
            self.expiry = datetime(2099, 1, 1, tzinfo=timezone.utc)

    modules = {
        'google.auth': SimpleNamespace(default=lambda **kwargs: (Credentials(), None)),
        'google.auth.exceptions': SimpleNamespace(TransportError=OSError),
    }
    monkeypatch.setattr(kube_client, 'import_module', modules.__getitem__)
    config = kubeconfig({'auth-provider': {'name': 'gcp'}})
    with KubernetesClient(kubeconfig=config) as client:
        client.list('pods')
        client.list('pods')
    metadata, token, first, second = http.requests
    assert metadata.options['headers']['Metadata-Flavor'] == 'Google'
    assert metadata.options['proxies'] == {}
    assert token.options['proxies']['https'] == 'http://proxy.example.test:8080'
    assert [r.options['headers']['Authorization'] for r in (first, second)] == ['Bearer adc-token'] * 2


@pytest.mark.parametrize('scheme', ['http', 'https'])
@pytest.mark.parametrize(
    'configured, preferred',
    [
        (
            {
                'http_proxy': 'lower-http',
                'HTTP_PROXY': 'upper-http',
                'https_proxy': 'lower-https',
                'HTTPS_PROXY': 'upper-https',
            },
            'lower-http',
        ),
        (
            {'http_proxy': '', 'HTTP_PROXY': 'upper-http', 'https_proxy': 'lower-https', 'HTTPS_PROXY': 'upper-https'},
            'upper-http',
        ),
        ({'HTTP_PROXY': 'upper-http'}, 'upper-http'),
        ({'https_proxy': 'lower-https', 'HTTPS_PROXY': 'upper-https'}, 'lower-https'),
        ({'HTTPS_PROXY': 'upper-https'}, 'upper-https'),
        ({'ALL_PROXY': 'all-schemes'}, None),
    ],
)
def test_kubernetes_api_uses_sdk_proxy_precedence_for_both_schemes(http, monkeypatch, scheme, configured, preferred):
    if os.name == 'nt' and len({key.lower() for key in configured}) != len(configured):
        pytest.skip('Windows environment keys are case-insensitive')
    for name in (
        'http_proxy',
        'HTTP_PROXY',
        'https_proxy',
        'HTTPS_PROXY',
        'all_proxy',
        'ALL_PROXY',
        'no_proxy',
        'NO_PROXY',
    ):
        monkeypatch.delenv(name, raising=False)
    for name, label in configured.items():
        monkeypatch.setenv(name, f'https://{label}.example.test:8080' if label else '')
    server = f'{scheme}://cluster.example.test'
    http.register_response('GET', server + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=kubeconfig(server=server)) as client:
        assert client.list('pods') == []
    (request,) = http.requests
    proxies = request.options['proxies']
    if preferred is None:
        assert proxies == {}
    else:
        assert (proxies.get(scheme) or proxies.get('all')) == f'https://{preferred}.example.test:8080'


def test_environment_proxy_routes_kubernetes_and_oidc_without_netrc(monkeypatch, tmp_path):
    requests_seen = []

    class ProxyProbe(BaseHTTPRequestHandler):
        def do_GET(self):
            requests_seen.append((self.path, self.headers.get('Authorization')))
            body = b'{"items": []}'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_CONNECT(self):
            requests_seen.append((self.path, self.headers.get('Authorization')))
            self.send_error(502)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), ProxyProbe) as proxy:
        thread = Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        try:
            proxy_url = f'http://127.0.0.1:{proxy.server_port}'
            monkeypatch.setenv('http_proxy', proxy_url)
            monkeypatch.setenv('https_proxy', proxy_url)
            monkeypatch.setenv('no_proxy', '')
            netrc = tmp_path / 'netrc'
            netrc.write_text('machine cluster.example.test login netrc-user password netrc-secret\n')
            netrc.chmod(0o600)
            monkeypatch.setenv('NETRC', str(netrc))
            api = 'http://cluster.example.test'
            with KubernetesClient(kubeconfig=kubeconfig(server=api)) as client:
                assert client.list('pods') == []
            provider = {
                'id-token': jwt(0),
                'idp-issuer-url': OIDC_ISSUER,
                'client-id': 'id',
                'client-secret': 'test',
                'refresh-token': 'secret',
            }
            config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})
            with KubernetesClient(kubeconfig=config) as client, pytest.raises(KubernetesConfigError):
                client.list('pods')
            assert requests_seen == [(api + '/api/v1/pods', None), ('issuer.example.test:443', None)]

            # Use the same server as the direct API to distinguish absolute-form proxied requests from origin form.
            monkeypatch.setenv('no_proxy', f'127.0.0.1:{proxy.server_port}')
            with KubernetesClient(kubeconfig=kubeconfig(server=proxy_url)) as client:
                assert client.list('pods') == []
            assert requests_seen[-1] == ('/api/v1/pods', None)
            other_port = 'http://127.0.0.1:1'
            with KubernetesClient(kubeconfig=kubeconfig(server=other_port)) as client:
                assert client.list('pods') == []
            assert requests_seen[-1] == (other_port + '/api/v1/pods', None)
            for exclusion in ('127.0.0.0/24', '127.0.0.1/24'):
                monkeypatch.setenv('no_proxy', exclusion)
                with KubernetesClient(kubeconfig=kubeconfig(server=proxy_url)) as client:
                    assert client.list('pods') == []
                assert requests_seen[-1] == ('/api/v1/pods', None)
                outside = 'http://127.0.1.1:1'
                with KubernetesClient(kubeconfig=kubeconfig(server=outside)) as client:
                    assert client.list('pods') == []
                assert requests_seen[-1] == (outside + '/api/v1/pods', None)
            monkeypatch.setenv('no_proxy', '127.0.0.1/0')
            with KubernetesClient(kubeconfig=kubeconfig(server=proxy_url)) as client:
                assert client.list('pods') == []
            assert requests_seen[-1] == (proxy_url + '/api/v1/pods', None)
        finally:
            proxy.shutdown()
            thread.join()


@pytest.mark.parametrize('oidc_discovery', [False, True], ids=['kubernetes-api', 'oidc-discovery'])
def test_tls_failure_does_not_attempt_direct_certificate_recovery(monkeypatch, mocker, oidc_discovery):
    monkeypatch.setenv('https_proxy', 'http://proxy.example.test:8080')
    monkeypatch.setenv('no_proxy', '')
    request = mocker.patch('requests.Session.get', side_effect=SSLError('certificate verification failed'))
    direct_socket = mocker.patch('datadog_checks.base.utils.http.create_socket_connection', side_effect=OSError)
    server = 'https://cluster.example.test:443'
    config = kubeconfig(server=server)
    if oidc_discovery:
        issuer = 'https://issuer.example.test:443'
        provider = {
            'id-token': jwt(0),
            'idp-issuer-url': issuer,
            'client-id': 'id',
            'client-secret': 'test',
            'refresh-token': 'synthetic',
        }
        config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}}, server=server)
        url = issuer + '/.well-known/openid-configuration'
        expected_error = KubernetesConfigError
    else:
        url = server + '/api/v1/pods'
        expected_error = HTTPClientSSLError
    with KubernetesClient(kubeconfig=config) as client, pytest.raises(expected_error):
        client.list('pods')
    assert request.call_count == 1
    assert request.call_args.args[0] == url
    assert request.call_args.kwargs['proxies']['https'] == 'http://proxy.example.test:8080'
    direct_socket.assert_not_called()


@pytest.mark.parametrize(
    'failure, message',
    [
        ('missing-context', 'Kubernetes kubeconfig does not set current-context'),
        ('unknown-context', 'Kubernetes kubeconfig current-context does not name a context'),
        ('missing-cluster', 'Kubernetes kubeconfig context does not name a cluster'),
    ],
)
def test_kubeconfig_selection_errors_identify_configuration_without_echoing_values(failure, message):
    config = kubeconfig({'token': 'synthetic-config-secret'})
    if failure == 'missing-context':
        del config['current-context']
    elif failure == 'unknown-context':
        config['current-context'] = 'test-private-context'
    else:
        config['contexts'][-1]['context']['cluster'] = 'test-private-cluster'
    with pytest.raises(KubernetesConfigError) as exc:
        KubernetesClient(kubeconfig=config)
    assert str(exc.value) == message


@pytest.mark.parametrize('variable', ['KUBERNETES_SERVICE_HOST', 'KUBERNETES_SERVICE_PORT'])
def test_absent_in_cluster_endpoint_setting_is_named(monkeypatch, variable):
    monkeypatch.setenv('KUBERNETES_SERVICE_HOST', 'test-private-host')
    monkeypatch.setenv('KUBERNETES_SERVICE_PORT', '123')
    monkeypatch.delenv(variable)
    with pytest.raises(KubernetesConfigError) as exc:
        KubernetesClient()
    assert str(exc.value) == f'Kubernetes in-cluster configuration requires {variable}'


def test_missing_google_auth_dependency_is_reported_without_import_error_details(http, mocker):
    mocker.patch.object(kube_client, 'import_module', side_effect=ImportError('test-private-import-details'))
    cfg = kubeconfig({'auth-provider': {'name': 'gcp'}})
    with KubernetesClient(kubeconfig=cfg) as client, pytest.raises(KubernetesConfigError) as exc:
        client.list('pods')
    assert str(exc.value) == 'Kubernetes GCP Application Default Credentials require google-auth'
    assert not http.requests


def test_invalid_kubeconfig_does_not_echo_secret(tmp_path):
    path = tmp_path / 'config.yaml'
    path.write_text('user: [synthetic-secret\n')
    with pytest.raises(KubernetesConfigError, match='kubeconfig') as exc:
        KubernetesClient(kubeconfig_path=path)
    assert 'synthetic-secret' not in str(exc.value)
    assert exc.value.__suppress_context__
