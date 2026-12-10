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
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest
import yaml

from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.base.utils import kube_client
from datadog_checks.base.utils.http_exceptions import HTTPClientSSLError, HTTPClientStatusError
from datadog_checks.base.utils.kube_client import KubernetesClient, KubernetesConfigError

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
    def create(instance, init_config, *, agnostic):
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
            'kubevirt.io',
            'v1',
            'vm',
            'virtualmachines',
            None,
            None,
            '/apis/kubevirt.io/v1/namespaces/vm/virtualmachines',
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
        (None, 'v1', 'system', 'endpoints', 'leader', None, '/api/v1/namespaces/system/endpoints/leader'),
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
    assert result == payload
    (request,) = http.requests
    assert request.options['headers']['Authorization'] == 'Bearer test-token'
    assert request.options['headers']['Accept'] == 'application/json'
    assert request.options['params'] == ({'fieldSelector': selector} if selector else None)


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
        assert settings['tls_server_name'] == 'api.test'
        assert settings['tls_verify'] is True
    assert http.requests[0].options['headers']['Authorization'] == 'Bearer file-token'
    assert not Path(settings['tls_cert']).exists()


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
        ({'token': 'inline', 'tokenFile': 'missing', 'exec': {}, 'username': 'u', 'password': 'p'}, 'Bearer inline'),
        ({'username': 'u', 'password': 'p'}, 'Basic dTpw'),
        ({}, None),
    ],
)
def test_authentication_precedence(http, user, expected):
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=kubeconfig(user)) as client:
        client.list('pods')
    assert http.requests[0].options['headers'].get('Authorization') == expected


def test_exec_expiry_and_cluster_info(http, tmp_path):
    counter = tmp_path / 'counter'
    program = """
import json, os, sys
from pathlib import Path
info = json.loads(os.environ['KUBERNETES_EXEC_INFO'])
assert info['spec']['cluster']['config'] == {'key': 'value'}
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
    )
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
        assert client.list('pods') == {'items': []}
    assert [request.options['headers']['Authorization'] for request in http.requests] == [
        'Bearer rejected',
        'Bearer renewed',
    ]


def test_exec_plugin_receives_file_backed_cluster_ca_data(http, tmp_path, monkeypatch):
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
    assert cluster['certificate-authority'] == 'ca.pem'
    assert base64.b64decode(cluster['certificate-authority-data']) == b'test-ca'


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


def test_exec_client_certificate_rotates(http, monkeypatch):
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


def test_oidc_refresh_discovers_endpoint_and_keeps_rotated_refresh_token(http, monkeypatch):
    endpoint = 'https://tokens.example.test/token/'
    monkeypatch.setenv('https_proxy', 'http://proxy.example.test:8080')
    monkeypatch.setenv('no_proxy', 'issuer.example.test:443')
    http.register_response(
        'GET',
        OIDC_ISSUER + '/.well-known/openid-configuration',
        FakeHTTPResponse(json_result={'token_endpoint': endpoint}),
    )
    http.register_response(
        'POST', endpoint, FakeHTTPResponse(json_result={'id_token': jwt(1), 'refresh_token': 'rotated'}), once=True
    )
    http.register_response('POST', endpoint, FakeHTTPResponse(json_result={'id_token': jwt(4070908800)}), once=True)
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    config = {
        'id-token': jwt(0),
        'refresh-token': 'old',
        'idp-issuer-url': OIDC_ISSUER,
        'client-id': 'u',
        'client-secret': 'p',
    }
    with KubernetesClient(kubeconfig=kubeconfig({'auth-provider': {'name': 'oidc', 'config': config}})) as client:
        for _ in range(3):
            client.list('pods')
    discoveries = [r for r in http.requests if r.url.startswith(OIDC_ISSUER)]
    assert [r.options['proxies'] for r in discoveries] == [{}, {}]
    posts = [r for r in http.requests if r.method == 'POST']
    assert all(r.options['proxies']['https'] == 'http://proxy.example.test:8080' for r in posts)
    assert [r.options['data']['refresh_token'] for r in posts] == ['old', 'rotated']
    assert [r.options['headers']['Authorization'] for r in posts] == ['Basic dTpw'] * 2
    api = [r for r in http.requests if r.url.startswith(SERVER)]
    assert [r.options['headers']['Authorization'] for r in api] == [
        f'Bearer {jwt(1)}',
        f'Bearer {jwt(4070908800)}',
        f'Bearer {jwt(4070908800)}',
    ]
    assert config['refresh-token'] == 'old'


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


@pytest.mark.parametrize('mode', ['restart', 'shared', 'bind-mount', 'failed-write', 'concurrent-write'])
def test_oidc_refresh_writes_selected_user_for_next_client(http, tmp_path, monkeypatch, caplog, mode):
    endpoint = OIDC_ISSUER + '/token'
    http.register_response(
        'GET',
        OIDC_ISSUER + '/.well-known/openid-configuration',
        FakeHTTPResponse(json_result={'token_endpoint': endpoint}),
    )
    http.register_response(
        'POST', endpoint, FakeHTTPResponse(json_result={'id_token': jwt(1), 'refresh_token': 'rotated'}), once=True
    )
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
    expected = {**provider, 'refresh-token': 'rotated', 'id-token': jwt(4070908800)}
    if mode in ('bind-mount', 'failed-write', 'concurrent-write'):

        def fail_replace(source, destination):
            if mode == 'concurrent-write':
                competing_config = yaml.safe_load(destination.read_bytes())
                competing_config['users'][0]['user']['auth-provider']['config'] = expected
                destination.write_text(yaml.safe_dump(competing_config), encoding='utf-8')
            failure = errno.EACCES if mode == 'failed-write' else errno.EBUSY
            raise OSError(failure, 'test-only error detail')

        monkeypatch.setattr(Path, 'replace', fail_replace)
    with KubernetesClient(kubeconfig_path=path) as first_client:
        if mode == 'shared':
            with KubernetesClient(kubeconfig_path=path) as second_client:
                first_client.list('pods')
                second_client.list('pods')
        elif mode == 'failed-write':
            first_client.list('pods')
            first_client.list('pods')
        elif mode == 'concurrent-write':
            with pytest.raises(KubernetesConfigError, match='oidc credentials'):
                first_client.list('pods')
            first_client.list('pods')
        else:
            first_client.list('pods')
            with KubernetesClient(kubeconfig_path=path) as second_client:
                second_client.list('pods')
    assert [r.options['data']['refresh_token'] for r in http.requests if r.method == 'POST'] == (
        ['old'] if mode == 'concurrent-write' else ['old', 'rotated']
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
    assert first['user']['token'] == 'fallback'
    assert second == {'name': 'unrelated', 'user': {'token': 'another-token'}}


def test_azure_refreshes_on_expiry(http, monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr('time.time', lambda: now)
    monkeypatch.setenv('https_proxy', 'http://proxy.example.test:8080')
    monkeypatch.setenv('no_proxy', 'cluster.example.test')
    token_url = 'https://login.microsoftonline.com/test-tenant/oauth2/token'
    http.register_response(
        'POST', token_url, FakeHTTPResponse(json_result={'access_token': 'new', 'expires_on': str(int(now) + 3600)})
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
    with KubernetesClient(kubeconfig=kubeconfig({'auth-provider': {'name': 'azure', 'config': config}})) as client:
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


def test_gcp_command_refresh_honors_token_and_expiry_keys(http):
    program = "print('{\"data\": {\"token\": \"refreshed\", \"expiry\": \"2099-01-01T00:00:00Z\"}}')"
    config = {
        'access-token': 'old',
        'expiry': '2000-01-01T00:00:00Z',
        'cmd-path': sys.executable,
        'cmd-args': f'-c {shlex.quote(program)}',
        'token-key': '{.data.token}',
        'expiry-key': '{.data.expiry}',
    }
    http.register_response('GET', SERVER + '/api/v1/pods', FakeHTTPResponse(json_result={'items': []}))
    with KubernetesClient(kubeconfig=kubeconfig({'auth-provider': {'name': 'gcp', 'config': config}})) as client:
        client.list('pods')
    assert http.requests[0].options['headers']['Authorization'] == 'Bearer refreshed'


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
                assert client.list('pods') == {'items': []}
            provider = {'id-token': jwt(0), 'idp-issuer-url': OIDC_ISSUER, 'client-id': 'id', 'refresh-token': 'secret'}
            config = kubeconfig({'auth-provider': {'name': 'oidc', 'config': provider}})
            with KubernetesClient(kubeconfig=config) as client, pytest.raises(KubernetesConfigError):
                client.list('pods')
            assert requests_seen == [(api + '/api/v1/pods', None), ('issuer.example.test:443', None)]

            # Use the same server as the direct API to distinguish absolute-form proxied requests from origin form.
            monkeypatch.setenv('no_proxy', f'127.0.0.1:{proxy.server_port}')
            with KubernetesClient(kubeconfig=kubeconfig(server=proxy_url)) as client:
                assert client.list('pods') == {'items': []}
            assert requests_seen[-1] == ('/api/v1/pods', None)
            other_port = 'http://127.0.0.1:1'
            with KubernetesClient(kubeconfig=kubeconfig(server=other_port)) as client:
                assert client.list('pods') == {'items': []}
            assert requests_seen[-1] == (other_port + '/api/v1/pods', None)
            monkeypatch.setenv('no_proxy', '127.0.0.0/8')
            with KubernetesClient(kubeconfig=kubeconfig(server=proxy_url)) as client:
                assert client.list('pods') == {'items': []}
            assert requests_seen[-1] == ('/api/v1/pods', None)
        finally:
            proxy.shutdown()
            thread.join()


def test_invalid_kubeconfig_does_not_echo_secret(tmp_path):
    path = tmp_path / 'config.yaml'
    path.write_text('user: [synthetic-secret\n')
    with pytest.raises(KubernetesConfigError, match='kubeconfig') as exc:
        KubernetesClient(kubeconfig_path=path)
    assert 'synthetic-secret' not in str(exc.value)
    assert exc.value.__suppress_context__
