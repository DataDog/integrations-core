# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import base64
import errno
import json
import logging
import os
import shlex
import ssl
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import import_module
from ipaddress import IPv4Network
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from types import EllipsisType, SimpleNamespace
from typing import Any, BinaryIO, Self
from urllib.parse import quote, quote_plus, urlsplit
from urllib.request import getproxies_environment, proxy_bypass_environment

import yaml

from .http import create_http_client, should_bypass_proxy
from .http_exceptions import HTTPClientError, HTTPClientStatusError
from .http_protocol import HTTPClient, HTTPRequestOptions

LOGGER = logging.getLogger(__name__)
SERVICE_ACCOUNT_DIR = Path('/var/run/secrets/kubernetes.io/serviceaccount')
EXEC_EXTENSION = 'client.authentication.k8s.io/exec'
CREDENTIAL_TIMEOUT = 30
EXPIRY_SKEW = 5 * 60


class KubernetesConfigError(ValueError):
    """Invalid Kubernetes configuration or unavailable credentials."""


class ProviderConfigurationError(KubernetesConfigError):
    """A fixed provider configuration diagnostic safe to expose without context."""


@dataclass(frozen=True, repr=False)
class Credential:
    authorization: str | None = None
    expires_at: float | None = None
    certificate: tuple[str, str] | None = None

    def expired(self, skew: int = 0) -> bool:
        return self.expires_at is not None and time.time() + skew >= self.expires_at


def _timestamp(value: str | datetime | None) -> float | None:
    if value is None:
        return None
    date = datetime.fromisoformat(value) if isinstance(value, str) else value
    return (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()


def _bearer(token: str, expiry: float | None = None) -> Credential:
    if not token or any(not 33 <= ord(char) <= 126 for char in token):
        raise KubernetesConfigError('Invalid Kubernetes bearer token')
    return Credential(f'Bearer {token}', expiry)


def _basic(username: str, password: str) -> str:
    return 'Basic ' + base64.b64encode(f'{username}:{password}'.encode('latin-1')).decode('ascii')


def _validate_server_url(value: str, *, https_only: bool = False, allow_query: bool = False) -> None:
    url = urlsplit(value)
    if (
        not value.startswith(('https://',) if https_only else ('http://', 'https://'))
        or url.port == 0
        or not url.hostname
        or url.username is not None
        or (url.query and not allow_query)
        or url.fragment
        or any(char.isspace() for char in value)
    ):
        raise KubernetesConfigError('Invalid Kubernetes or identity provider server URL')


def _file(base: Path, name: str) -> Path:
    return base / Path(name).expanduser()


def _existing_tls_path(base: Path, filename: str, *, allow_directory: bool = False) -> Path:
    path = _file(base, filename)
    exists = path.exists() if allow_directory else path.is_file()
    if not exists:
        raise FileNotFoundError
    return path


def _read_token(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8').strip()
    except (OSError, ValueError):
        raise KubernetesConfigError('Cannot read Kubernetes token file') from None


def _copy_inline_config(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _copy_inline_config(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_copy_inline_config(item) for item in value]
    return value


KubeconfigEntry = tuple[dict, Path | None]


def _parse_kubeconfig(contents: bytes) -> dict:
    config = yaml.safe_load(contents)
    if not isinstance(config, dict):
        raise KubernetesConfigError('Kubernetes kubeconfig file is empty or not a mapping')
    return config


def _load_kubeconfigs(paths: tuple[Path, ...]) -> list[KubeconfigEntry]:
    configs = []
    for path in paths:
        try:
            with _open_kubeconfig(path) as stream:
                configs.append((_parse_kubeconfig(stream.read()), path))
        except FileNotFoundError:
            continue
    return configs


def _named_entries(configs: list[KubeconfigEntry], section: str) -> dict[str, KubeconfigEntry]:
    entries = {}
    for config, source in configs:
        for entry in config.get(section) or ():
            entries.setdefault(entry['name'], (entry, source))
    return entries


def _select_kubeconfig(configs: list[KubeconfigEntry]) -> tuple[KubeconfigEntry, KubeconfigEntry]:
    current = next((config['current-context'] for config, _ in reversed(configs) if 'current-context' in config), None)
    if current is None or current == '':
        raise KubernetesConfigError('Kubernetes kubeconfig does not set current-context')
    contexts = _named_entries(configs, 'contexts')
    if current not in contexts:
        raise KubernetesConfigError('Kubernetes kubeconfig current-context does not name a context')
    context = contexts[current][0]['context']
    clusters = _named_entries(configs, 'clusters')
    cluster_name = context.get('cluster')
    if not cluster_name or cluster_name not in clusters:
        raise KubernetesConfigError('Kubernetes kubeconfig context does not name a cluster')
    return clusters[cluster_name], _named_entries(configs, 'users').get(context.get('user'), ({}, None))


def _kubeconfig_binding(cluster_entry: KubeconfigEntry, user_entry: KubeconfigEntry) -> tuple[object, ...]:
    cluster, cluster_path = cluster_entry
    user, user_path = user_entry
    settings = cluster['cluster']
    server = settings['server'].rstrip('/')
    binding = (cluster['name'], cluster_path, user.get('name'), user_path, server, settings.get('tls-server-name'))
    if not server.startswith('https://'):
        return binding
    verify = not settings.get('insecure-skip-tls-verify', False)
    user_settings = user.get('user') or {}
    files = ((user_settings, 'client-certificate'), (user_settings, 'client-key'))
    if verify:
        files += ((settings, 'certificate-authority'),)
    # Match the configured TLS sources, not their contents: mounted files can rotate in place.
    tls_sources = []
    for config, key in files:
        if data := config.get(key + '-data'):
            tls_sources.append((''.join(data.split()), None))
        else:
            tls_sources.append((None, config.get(key) or None))
    return (*binding, verify, tuple(tls_sources))


def _new_http(instance: dict, *, tls_server_name: str | None = None) -> HTTPClient:
    # Certificate recovery can open a direct, unverified connection outside the selected proxy route.
    http = create_http_client(
        {'allow_redirects': False, **instance},
        {'use_agent_proxy': False},
        agnostic=True,
        aia_chasing_max_depth=0,
        tls_server_name=tls_server_name,
        tls_verify_proxy=True,
        tls_client_cert_error=KubernetesConfigError,
    )
    # Only the explicit per-request proxies below may come from the environment.
    http.trust_env = False
    return http


def _canonical_proxy_exclusion(value: str) -> str:
    address, _, bits = value.partition('/')
    # Requests masks host bits on IPv4 CIDRs with numeric prefix lengths from 1 to 32.
    if bits.isdecimal() and len(bits) <= 2 and 1 <= int(bits) <= 32:
        try:
            return str(IPv4Network((address, int(bits)), strict=False))
        except ValueError:
            pass
    return value


def _environment_proxies(url: str, *, kubernetes_api: bool = False) -> dict[str, str]:
    environment = getproxies_environment()
    if kubernetes_api:
        # SDK 35.0.0 uses one proxy for either API scheme, preferring nonempty HTTP settings.
        proxy = next(
            (value for key in ('http_proxy', 'HTTP_PROXY', 'https_proxy', 'HTTPS_PROXY') if (value := os.getenv(key))),
            None,
        )
        proxies = {'http': proxy, 'https': proxy} if proxy else {}
    else:
        proxies = {key: environment[key] for key in ('http', 'https', 'all') if key in environment}
    if proxies and (excluded := environment.get('no')):
        exclusions = [
            _canonical_proxy_exclusion(entry.strip().lower()) for entry in excluded.split(',') if entry.strip()
        ]
        parsed = urlsplit(url)
        authority = parsed.netloc
        if parsed.port is None:
            authority += ':443' if parsed.scheme == 'https' else ':80'
        # The stdlib handles host:port matching; the base helper also handles CIDR exclusions.
        if proxy_bypass_environment(authority, {'no': ','.join(exclusions)}) or should_bypass_proxy(url, exclusions):
            return {}
    return proxies


def _split_gcp_command(value: str) -> list[str]:
    if sys.platform != 'win32':
        return shlex.split(value)
    from ctypes import POINTER, WinDLL, WinError, byref, c_int, c_void_p, get_last_error
    from ctypes.wintypes import LPCWSTR, LPWSTR

    parse = WinDLL('shell32', use_last_error=True).CommandLineToArgvW
    parse.argtypes = (LPCWSTR, POINTER(c_int))
    parse.restype = POINTER(LPWSTR)
    free = WinDLL('kernel32').LocalFree
    free.argtypes = (c_void_p,)
    free.restype = c_void_p
    count = c_int()
    # Supplying argv[0] avoids the parser's special handling of the executable name.
    parts = parse(f'gcp {value}', byref(count))
    if not parts:
        raise WinError(get_last_error())
    try:
        return parts[1 : count.value]
    finally:
        free(parts)


def _command(args: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> Any:
    # Both argv and output may contain credentials. Never surface either in diagnostics.
    result = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        timeout=CREDENTIAL_TIMEOUT,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


class KubernetesClient:
    """Read Kubernetes resources as JSON using a trusted kubeconfig or a mounted service account.

    With no `kubeconfig_path`, omitting `kubeconfig` or passing an empty mapping uses the mounted service account.
    A supplied `kubeconfig_path`, even an empty string, selects kubeconfig validation and never falls back.

    A kubeconfig can run credential plugins and reference local files. Only use configurations supplied by a trusted
    administrator. Reuse this client across requests to retain refreshed credentials. Close it to release its HTTP
    connections and any temporary TLS files. Use one client per check, not concurrently across threads.
    """

    def __init__(
        self,
        *,
        kubeconfig: Mapping[str, Any] | None = None,
        kubeconfig_path: str | os.PathLike[str] | None = None,
        timeout: float | None | EllipsisType = ...,
    ) -> None:
        if kubeconfig is not None and kubeconfig_path is not None:
            raise KubernetesConfigError('Specify inline kubeconfig or a kubeconfig path, not both')
        self._request_options: HTTPRequestOptions = {} if isinstance(timeout, EllipsisType) else {'timeout': timeout}
        self._files: TemporaryDirectory | None = None
        self._exec_files: TemporaryDirectory | None = None
        self._http: HTTPClient | None = None
        self._closed = False
        self._auth: LegacyAuth | None = None
        self._active_certificate: tuple[str, str] | None = None
        self._client_cert_files: tuple[Path, ...] = ()
        self._ca_file: Path | None = None
        self._active_tls_file_versions: tuple[tuple[int, ...], ...] = ()
        self._exec_cached: Credential | None = None
        self._token_file: Path | None = None
        self._exec: dict = {}
        self._tls: dict = {}
        self._user: dict = {}
        self._cluster: dict = {}
        self._user_base = self._cluster_base = Path.cwd()

        try:
            if kubeconfig or kubeconfig_path is not None:
                self._configure(kubeconfig, kubeconfig_path)
            else:
                self._configure_in_cluster()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError) as exc:
            self.close()
            if isinstance(exc, KubernetesConfigError):
                raise
            raise KubernetesConfigError('Cannot load Kubernetes kubeconfig or service account configuration') from None

    def _configure(self, inline: Mapping[str, Any] | None, path: str | os.PathLike[str] | None) -> None:
        if path is None:
            paths: tuple[Path, ...] = ()
            configs = [(_copy_inline_config(inline or {}), None)]
        else:
            paths = tuple(
                Path(filename).expanduser().absolute()
                for filename in dict.fromkeys(os.fsdecode(path).split(os.pathsep))
                if filename
            )
            configs = _load_kubeconfigs(paths)
        cluster_entry, user_entry = _select_kubeconfig(configs)
        cluster, cluster_file = cluster_entry
        user, user_file = user_entry
        self._cluster = cluster['cluster']
        self._user = user.get('user') or {}
        self._cluster_base = cluster_file.parent if cluster_file else Path.cwd()
        self._user_base = user_file.parent if user_file else Path.cwd()
        self._server = self._cluster['server'].rstrip('/')
        _validate_server_url(self._server)
        self._exec = self._user.get('exec') or {}
        provider = self._user.get('auth-provider') or {}
        if provider.get('name') in ('azure', 'gcp', 'oidc'):
            self._auth = LegacyAuth(provider, cluster_entry, user_entry, paths)
        if self._user.get('tokenFile') and 'token' not in self._user:
            self._token_file = _file(self._user_base, self._user['tokenFile'])
        if self._server.startswith('https://'):
            # SDK 35.0.0 resolves these paths against the cluster entry even in split kubeconfigs.
            self._client_cert_files = tuple(
                _file(self._cluster_base, self._user[key])
                for key in ('client-certificate', 'client-key')
                if self._user.get(key) and not self._user.get(key + '-data')
            )
            verify = not self._cluster.get('insecure-skip-tls-verify', False)
            ca = self._tls_file(self._cluster, 'certificate-authority', self._cluster_base) if verify else None
            if ca is not None and not self._cluster.get('certificate-authority-data'):
                self._ca_file = Path(ca)
            self._tls = {'tls_verify': verify, 'tls_ca_cert': ca}

    def _configure_in_cluster(self) -> None:
        host = os.environ.get('KUBERNETES_SERVICE_HOST')
        port = os.environ.get('KUBERNETES_SERVICE_PORT')
        if not host:
            raise KubernetesConfigError('Kubernetes in-cluster configuration requires KUBERNETES_SERVICE_HOST')
        if not port:
            raise KubernetesConfigError('Kubernetes in-cluster configuration requires KUBERNETES_SERVICE_PORT')
        if any(c in host for c in '/\\?#@') or not port.isdecimal() or not 0 < int(port) <= 65535:
            raise KubernetesConfigError('Invalid Kubernetes service host or port')
        if ':' in host and not host.startswith('['):
            host = f'[{host}]'
        self._server = f'https://{host}:{port}'
        _validate_server_url(self._server)
        ca = SERVICE_ACCOUNT_DIR / 'ca.crt'
        if not ca.is_file() or ca.stat().st_size == 0:
            raise KubernetesConfigError('Kubernetes service account CA is missing or empty')
        self._ca_file = ca
        self._tls = {'tls_ca_cert': str(ca)}
        self._token_file = SERVICE_ACCOUNT_DIR / 'token'

    def _tls_file(self, config: Mapping[str, Any], key: str, base: Path) -> str | None:
        if data := config.get(key + '-data'):
            if self._files is None:
                self._files = TemporaryDirectory(prefix='dd-kube-')
            output = Path(self._files.name) / key
            output.write_bytes(base64.b64decode(''.join(data.split()), validate=True))
            return str(output)
        if filename := config.get(key):
            try:
                return str(_existing_tls_path(base, filename))
            except FileNotFoundError:
                raise KubernetesConfigError('Kubernetes TLS file is missing') from None
        return None

    def _exec_credential(self) -> Credential:
        version = self._exec['apiVersion']
        info: dict = {'kind': 'ExecCredential', 'apiVersion': version, 'spec': {'interactive': False}}
        if self._exec.get('provideClusterInfo'):
            cluster = self._cluster.copy()
            for extension in cluster.get('extensions') or ():
                if extension['name'] == EXEC_EXTENSION:
                    cluster['config'] = extension['extension']
                    break
            info['spec']['cluster'] = cluster
        env = os.environ.copy()
        env.update({item['name']: item['value'] for item in (self._exec.get('env') or ())})
        env['KUBERNETES_EXEC_INFO'] = json.dumps(info)
        if self._exec.get('interactiveMode') == 'Always':
            raise KubernetesConfigError('Kubernetes exec plugin requires interactive input')
        command = self._exec['command']
        if sys.platform == 'win32' and ('/' in command or '\\' in command):
            path = PureWindowsPath(command)
            if not path.anchor:
                # Windows does not resolve the executable against subprocess cwd when shell is disabled.
                command = str(self._cluster_base.joinpath(*path.parts))
        result = _command([command, *(self._exec.get('args') or ())], cwd=self._cluster_base, env=env)
        if result['apiVersion'] != version or result['kind'] != 'ExecCredential':
            raise KubernetesConfigError('Unexpected Kubernetes exec credential type or version')
        status = result['status']
        expiry = _timestamp(status.get('expirationTimestamp'))
        if token := status.get('token'):
            return _bearer(token, expiry)
        if (certificate := status.get('clientCertificateData')) and (key := status.get('clientKeyData')):
            if expiry is None and isinstance(certificate, str):
                from cryptography.x509 import load_pem_x509_certificate

                try:
                    expiry = load_pem_x509_certificate(certificate.encode('utf-8')).not_valid_after_utc.timestamp()
                except ValueError:
                    # TLS setup will reject and evict an unusable pair without falling back to another identity.
                    pass
            return Credential(expires_at=expiry, certificate=(certificate, key))
        raise KubernetesConfigError('Kubernetes exec plugin returned no credentials')

    def _authorization(self) -> Credential:
        if self._auth is not None:
            if credential := self._auth.credential():
                return credential
        if token := self._user.get('token'):
            return _bearer(token)
        if self._token_file is not None:
            return _bearer(_read_token(self._token_file))
        if self._exec:
            cached = self._exec_cached
            if cached is not None and not cached.expired():
                return cached
            try:
                self._exec_cached = self._exec_credential()
                return self._exec_cached
            except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
                if cached is not None:
                    raise KubernetesConfigError('Kubernetes exec credential refresh failed') from None
                LOGGER.warning('Kubernetes exec credential plugin failed')
        if self._user.get('username') is not None and self._user.get('password') is not None:
            try:
                return Credential(_basic(self._user['username'], self._user['password']))
            except ValueError:
                raise KubernetesConfigError('Invalid Kubernetes basic credentials') from None
        return Credential()

    def _tls_file_versions(self, credential: Credential) -> tuple[tuple[int, ...], ...]:
        paths = self._client_cert_files if credential.certificate is None else ()
        if self._ca_file is not None:
            paths += (self._ca_file,)
        versions = []
        try:
            for path in paths:
                # Inspect the file behind any symlink and fail before sending if it is no longer readable.
                with path.open('rb') as stream:
                    info = os.fstat(stream.fileno())
                versions.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        except OSError:
            raise KubernetesConfigError('Cannot read Kubernetes TLS file') from None
        return tuple(versions)

    def _connect(self, credential: Credential) -> HTTPClient:
        if self._http is not None:
            self._http.close()
            self._http = None
        if self._exec_files is not None:
            self._exec_files.cleanup()
            self._exec_files = None
        tls = self._tls.copy()
        if self._server.startswith('https://'):
            # Never let OpenSSL prompt for a client key passphrase in the Agent process.
            tls['tls_private_key_password'] = ''
            try:
                if credential.certificate is not None:
                    self._exec_files = TemporaryDirectory(prefix='dd-kube-exec-')
                    base = Path(self._exec_files.name)
                    for name, pem in zip(('tls_cert', 'tls_private_key'), credential.certificate, strict=True):
                        path = base / name
                        path.write_text(pem, encoding='utf-8')
                        tls[name] = str(path)
                    # Validate before the next request can depend on a cached pair.
                    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_cert_chain(
                        tls['tls_cert'], tls['tls_private_key'], password=tls['tls_private_key_password']
                    )
                else:
                    tls['tls_cert'] = self._tls_file(self._user, 'client-certificate', self._cluster_base)
                    tls['tls_private_key'] = self._tls_file(self._user, 'client-key', self._cluster_base)
            except (OSError, TypeError, ValueError):
                if credential.certificate is not None and credential is self._exec_cached:
                    self._exec_cached = None
                    if self._exec_files is not None:
                        self._exec_files.cleanup()
                        self._exec_files = None
                raise KubernetesConfigError('Cannot load Kubernetes client TLS credentials') from None
        return _new_http(tls, tls_server_name=self._cluster.get('tls-server-name'))

    def list(
        self,
        resource: str,
        *,
        group: str | None = None,
        version: str = 'v1',
        namespace: str | None = None,
        field_selector: str | None = None,
    ) -> list[dict[str, Any]]:
        """List resources, returning only the collection's JSON objects."""
        params = {'fieldSelector': field_selector} if field_selector is not None else None
        result = self._get(resource, group, version, namespace, params=params)
        items = result.get('items')
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ValueError('Kubernetes API did not return an items array of objects')
        return items

    def read(
        self,
        resource: str,
        name: str,
        *,
        namespace: str,
        group: str | None = None,
        version: str = 'v1',
    ) -> dict[str, Any]:
        """Read one named resource in a namespace, returning its JSON object."""
        if not namespace or not name:
            raise ValueError('Kubernetes named reads require a namespace and name')
        return self._get(resource, group, version, namespace, name=name)

    def _get(
        self,
        resource: str,
        group: str | None,
        version: str,
        namespace: str | None,
        *,
        name: str | None = None,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError('Kubernetes client is closed')
        parts = ['api', version] if group is None else ['apis', group, version]
        if namespace is not None:
            parts.extend(('namespaces', namespace))
        parts.append(resource)
        if name is not None:
            parts.append(name)
        if any(part in ('', '.', '..') or '/' in part or '\\' in part for part in parts):
            raise ValueError('Invalid Kubernetes resource path')
        url = f'{self._server}/' + '/'.join(quote(part, safe='') for part in parts)
        credential = self._authorization()
        file_versions = self._tls_file_versions(credential)
        if (
            self._http is None
            or self._active_certificate != credential.certificate
            or self._active_tls_file_versions != file_versions
        ):
            self._http = self._connect(credential)
            self._active_certificate = credential.certificate
            self._active_tls_file_versions = file_versions
        headers = {'Accept': 'application/json'}
        if credential.authorization is not None:
            headers['Authorization'] = credential.authorization
        with self._http.get(
            url,
            headers=headers,
            params=params,
            proxies=_environment_proxies(url, kubernetes_api=True),
            **self._request_options,
        ) as response:
            if not 200 <= response.status_code < 300:
                if response.status_code == 401 and credential is self._exec_cached:
                    self._exec_cached = None
                raise HTTPClientStatusError(f'Kubernetes API returned HTTP {response.status_code}', response=response)
            try:
                result = response.json()
            except ValueError:
                raise ValueError('Kubernetes API did not return JSON') from None
            if not isinstance(result, dict):
                raise ValueError('Kubernetes API did not return a JSON object')
            return result

    def close(self) -> None:
        """Close connections and remove temporary TLS files."""
        self._closed = True
        if self._http is not None:
            self._http.close()
        if self._exec_files is not None:
            self._exec_files.cleanup()
        if self._files is not None:
            self._files.cleanup()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _open_kubeconfig_file(path: Path, *, writable: bool) -> BinaryIO:
    if writable:
        try:
            return path.open('r+b', buffering=0)
        except OSError as exc:
            if not isinstance(exc, PermissionError) and exc.errno != errno.EROFS:
                raise
    return path.open('rb', buffering=0)


@contextmanager
def _lock_kubeconfig(stream: BinaryIO, deadline: float) -> Iterator[None]:
    fd = stream.fileno()
    if os.name == 'nt':
        import msvcrt

        # Lock a byte beyond the file contents; Windows byte-range locks also affect ordinary reads.
        lock_offset = 1 << 31
        stream.seek(lock_offset)

        def lock() -> None:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

        def unlock() -> None:
            stream.seek(lock_offset)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        mode = fcntl.LOCK_EX if stream.writable() else fcntl.LOCK_SH

        def lock() -> None:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)

        def unlock() -> None:
            fcntl.flock(fd, fcntl.LOCK_UN)

    while True:
        try:
            lock()
            break
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}:
                raise
            if time.monotonic() >= deadline:
                raise KubernetesConfigError('Timed out waiting to refresh the Kubernetes kubeconfig') from None
            time.sleep(0.05)
    try:
        stream.seek(0)
        yield
    finally:
        unlock()


@contextmanager
def _open_kubeconfig(path: Path) -> Iterator[BinaryIO]:
    stream = _open_kubeconfig_file(path, writable=True)
    with stream, _lock_kubeconfig(stream, time.monotonic() + CREDENTIAL_TIMEOUT):
        yield stream


@contextmanager
def _lock_kubeconfig_files(paths: tuple[Path, ...], user_path: Path) -> Iterator[dict[Path, BinaryIO]]:
    by_identity: dict[tuple[int, int], BinaryIO] = {}
    by_path: dict[Path, BinaryIO] = {}
    with ExitStack() as stack:
        # Open the user file first so its descriptor supplies the lock mode for all of its aliases.
        for path in dict.fromkeys((user_path, *paths)):
            try:
                stream = _open_kubeconfig_file(path, writable=path == user_path)
            except FileNotFoundError:
                if path == user_path:
                    raise
                continue
            stack.enter_context(stream)
            stat = os.fstat(stream.fileno())
            if not stat.st_ino:
                raise ProviderConfigurationError('Cannot verify kubeconfig file identity')
            by_path[path] = by_identity.setdefault((stat.st_dev, stat.st_ino), stream)
        # Cooperating refreshes lock by physical identity, independent of kubeconfig merge precedence.
        deadline = time.monotonic() + CREDENTIAL_TIMEOUT
        for identity in sorted(by_identity):
            stack.enter_context(_lock_kubeconfig(by_identity[identity], deadline))
        yield by_path


class LegacyAuth:
    _CREDENTIAL_FIELDS = {
        'gcp': {'access-token', 'expiry'},
        'azure': {'access-token', 'expires-on', 'refresh-token'},
        'oidc': {'id-token', 'refresh-token'},
    }

    def __init__(
        self, provider: dict, cluster_entry: KubeconfigEntry, user_entry: KubeconfigEntry, paths: tuple[Path, ...]
    ) -> None:
        user, source = user_entry
        self._name = provider['name']
        self._has_config = 'config' in provider
        self._config: dict = dict(provider.get('config') or {})
        self._disk_config = self._config
        self._base = source.parent if source is not None else Path.cwd()
        self._source = source
        self._user = user['name']
        self._paths = paths
        self._binding = _kubeconfig_binding(cluster_entry, user_entry) if source is not None else None
        self._cached: Credential | None = None

    def credential(self) -> Credential | None:
        skew = EXPIRY_SKEW if self._name == 'gcp' else 0
        if self._cached is not None and not self._cached.expired(skew):
            return self._cached
        try:
            locked_files = (
                _lock_kubeconfig_files(self._paths, self._source) if self._source is not None else nullcontext({})
            )
            with locked_files as files:
                stream = files[self._source] if self._source is not None else None
                original = stream.read() if stream is not None else b''
                if stream is not None:
                    self._reload_credentials(original, files)
                can_write = stream is None or stream.writable()
                if self._name == 'gcp':
                    credential, updates = self._gcp()
                elif self._name == 'azure':
                    credential, updates = self._azure()
                else:
                    credential, updates = self._oidc(can_write=can_write)
                if updates:
                    self._update(updates, files, original)
                self._cached = credential
        except ProviderConfigurationError:
            raise
        except (
            AttributeError,
            HTTPClientError,
            ImportError,
            KeyError,
            OSError,
            ValueError,
            TypeError,
            OverflowError,
            subprocess.SubprocessError,
            yaml.YAMLError,
        ):
            raise KubernetesConfigError(f'Cannot load Kubernetes {self._name} credentials') from None
        return self._cached

    def _gcp(self) -> tuple[Credential, dict]:
        token = self._config.get('access-token')
        if token:
            current = _bearer(token, _timestamp(self._config.get('expiry')))
            if not current.expired(EXPIRY_SKEW):
                return current, {}
        if cmd := self._config.get('cmd-path'):
            if 'cmd-args' in self._config:
                args = [cmd, *_split_gcp_command(self._config['cmd-args'])]
            else:
                args = _split_gcp_command(cmd)
            result = _command(args)
            token = self._gcp_field(result, 'token-key', 'access_token')
            deadline = self._gcp_field(result, 'expiry-key', 'token_expiry')
        else:
            token, deadline = _google_credentials()
        expiry = _timestamp(deadline)
        credential = _bearer(token, expiry)
        deadline = datetime.fromtimestamp(expiry, timezone.utc).isoformat() if expiry is not None else None
        return credential, {'access-token': token, 'expiry': deadline}

    def _gcp_field(self, result: dict, config_key: str, fallback: str) -> str:
        if path := self._config.get(config_key):
            try:
                value = result
                for part in path.removeprefix('{').removesuffix('}').removeprefix('.').split('.'):
                    value = value[part]
                return value
            except KeyError:
                pass  # SDK versions also accept the gcloud credential object regardless of configured selectors.
        return result['credential'][fallback]

    def _azure(self) -> tuple[Credential | None, dict]:
        if not (token := self._config.get('access-token')):
            return None, {}
        expires = _azure_expiry(self._config.get('expires-on'))
        current = _bearer(token, expires)
        if not current.expired():
            return current, {}
        tenant = self._config['tenant-id']
        if tenant in ('', '.', '..') or any(
            c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-' for c in tenant
        ):
            raise KubernetesConfigError('Invalid Azure tenant ID')
        url = f'https://login.microsoftonline.com/{tenant}/oauth2/token'
        data = {
            'grant_type': 'refresh_token',
            'refresh_token': self._config['refresh-token'],
            'client_id': self._config['client-id'],
            'resource': self._config.get('apiserver-id', '00000002-0000-0000-c000-000000000000'),
        }
        http = _new_http({})
        try:
            result = _token_response(http, url, data, {})
        finally:
            http.close()
        credential = _bearer(result['access_token'], _azure_expiry(result['expires_on']))
        return credential, {'access-token': result['access_token'], 'expires-on': str(result['expires_on'])}

    def _oidc(self, *, can_write: bool) -> tuple[Credential | None, dict]:
        token = self._config.get('id-token')
        # SDK 35.0.0 permits an omitted config but requires an ID token when config is present.
        if self._has_config and token is None:
            raise ProviderConfigurationError('Kubernetes OIDC config requires an id-token')
        current = _oidc_credential(token)
        if current is None or not current.expired():
            return current, {}
        if not can_write:
            raise KubernetesConfigError('Kubernetes kubeconfig cannot store refreshed OIDC credentials')
        client_secret = self._config.get('client-secret')
        if client_secret is None:
            raise KubernetesConfigError('Kubernetes oidc credentials require client-secret for renewal')
        issuer = self._config['idp-issuer-url']
        _validate_server_url(issuer, https_only=True)
        with TemporaryDirectory(prefix='dd-kube-oidc-') as folder:
            tls = {}
            if pem := self._config.get('idp-certificate-authority-data'):
                path = Path(folder) / 'ca.crt'
                path.write_bytes(base64.b64decode(''.join(pem.split()), validate=True))
                tls['tls_ca_cert'] = str(path)
            elif ca := self._config.get('idp-certificate-authority'):
                try:
                    tls['tls_ca_cert'] = str(_existing_tls_path(self._base, ca, allow_directory=True))
                except FileNotFoundError:
                    raise ProviderConfigurationError('Configured Kubernetes OIDC CA does not exist') from None
            http = _new_http(tls)
            discovery_url = issuer.rstrip('/') + '/.well-known/openid-configuration'
            try:
                with http.get(
                    discovery_url, timeout=CREDENTIAL_TIMEOUT, proxies=_environment_proxies(discovery_url)
                ) as response:
                    response.raise_for_status()
                    if response.status_code != 200:
                        raise KubernetesConfigError('OIDC discovery did not return an endpoint')
                    discovery = response.json()
                if discovery.get('issuer') != issuer:
                    raise KubernetesConfigError('OIDC discovery issuer does not match the configured issuer')
                endpoint = discovery['token_endpoint']
                _validate_server_url(endpoint, https_only=True, allow_query=True)
                # OAuth 2.0 §2.3.1 form-encodes each component before applying HTTP Basic.
                headers = {'Authorization': _basic(quote_plus(self._config['client-id']), quote_plus(client_secret))}
                data = {'grant_type': 'refresh_token', 'refresh_token': self._config['refresh-token']}
                result = _token_response(http, endpoint, data, headers)
            finally:
                http.close()
        credential = _oidc_credential(result['id_token'])
        if credential is None:
            raise KubernetesConfigError('OIDC refresh did not return an ID token')
        updates = {'id-token': result['id_token']}
        if result.get('refresh_token'):
            updates['refresh-token'] = result['refresh_token']
        return credential, updates

    def _update(self, updates: dict, files: dict[Path, BinaryIO], original: bytes) -> None:
        refreshed = {**self._config, **updates}
        if self._source is not None:
            try:
                self._write_config(files, original, refreshed)
            except OSError:
                LOGGER.warning('Could not persist refreshed Kubernetes %s credentials', self._name)
            else:
                self._disk_config = refreshed
        self._config = refreshed

    def _bound_config(self, contents: bytes, files: dict[Path, BinaryIO]) -> dict:
        assert self._source is not None
        error = 'Kubeconfig cluster binding changed or cannot be verified'
        try:
            config = _parse_kubeconfig(contents)
            parsed = {files[self._source]: config}
            configs: list[KubeconfigEntry] = []
            for path in self._paths:
                stream = files.get(path)
                try:
                    info = path.stat()
                except FileNotFoundError:
                    if stream is None:
                        continue
                    raise
                # A path may have appeared or been replaced by an editor that ignores the locks.
                if stream is None or not os.path.samestat(os.fstat(stream.fileno()), info):
                    raise ProviderConfigurationError(error)
                if stream not in parsed:
                    stream.seek(0)
                    parsed[stream] = _parse_kubeconfig(stream.read())
                configs.append((parsed[stream], path))
            if _kubeconfig_binding(*_select_kubeconfig(configs)) == self._binding:
                return config
        except (OSError, ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError):
            pass
        raise ProviderConfigurationError(error) from None

    def _reload_credentials(self, contents: bytes, files: dict[Path, BinaryIO]) -> None:
        _, _, latest, self._has_config = self._file_credentials(self._bound_config(contents, files))
        if latest != self._disk_config:
            self._disk_config = self._config = latest

    def _file_credentials(self, config: dict) -> tuple[list[dict], int, dict, bool]:
        users = config['users']
        index = next((i for i, entry in enumerate(users) if entry['name'] == self._user), None)
        if index is None:
            raise KubernetesConfigError('Kubeconfig user changed during refresh')
        provider = users[index]['user']['auth-provider']
        latest = provider.get('config') or {}
        fields = self._CREDENTIAL_FIELDS[self._name]
        settings = {key: value for key, value in self._config.items() if key not in fields}
        latest_settings = {key: value for key, value in latest.items() if key not in fields}
        if provider['name'] != self._name or latest_settings != settings:
            raise KubernetesConfigError('Kubeconfig provider settings changed; recreate the client')
        return users, index, latest, 'config' in provider

    def _write_config(self, files: dict[Path, BinaryIO], original: bytes, refreshed: dict) -> None:
        assert self._source is not None
        stream = files[self._source]
        for attempt in range(2):
            config = yaml.safe_load(original)
            users, index, _, _ = self._file_credentials(config)
            entry = users[index]
            user = entry['user']
            provider = user['auth-provider']
            # Do not mutate another user that shares the original fields through a YAML alias.
            refreshed_user = {**user, 'auth-provider': {**provider, 'config': refreshed}}
            users[index] = {**entry, 'user': refreshed_user}
            payload = yaml.safe_dump(config, sort_keys=False).encode('utf-8')
            try:
                stream.seek(0)
                current = stream.read()
                # The lock coordinates helper instances, not unrelated editors that ignore it.
                same_file = os.path.samestat(os.fstat(stream.fileno()), self._source.stat())
            except OSError:
                raise KubernetesConfigError('Cannot verify kubeconfig before write-back') from None
            if not same_file:
                raise KubernetesConfigError('Kubeconfig was replaced during refresh')
            current_config = self._bound_config(current, files)
            if current == original:
                break
            _, _, latest, _ = self._file_credentials(current_config)
            if latest != self._disk_config:
                self._disk_config = self._config = latest
                raise KubernetesConfigError('Kubeconfig credentials changed during refresh')
            if attempt:
                raise OSError('Unrelated kubeconfig edits prevented credential write-back')
            original = current
        if not stream.writable():
            raise OSError('Kubernetes kubeconfig is read-only')
        stream.seek(0)
        try:
            if stream.write(payload) != len(payload):
                raise OSError('Incomplete write of Kubernetes kubeconfig')
            stream.truncate()
        except OSError:
            # The same-inode update preserves ACLs, but a failed write may have changed a prefix of the file.
            try:
                stream.seek(0)
                remaining = memoryview(original)
                for _ in range(8):
                    if not remaining:
                        break
                    count = stream.write(remaining)
                    if not count:
                        break
                    remaining = remaining[count:]
                if remaining:
                    raise OSError('Incomplete restoration of Kubernetes kubeconfig')
                stream.truncate()
            except OSError:
                LOGGER.warning('Could not restore Kubernetes kubeconfig after failed write')
            raise


def _azure_expiry(value: int | str | None) -> float | None:
    if value is None:
        return None
    return float(value) if isinstance(value, int) or value.isdecimal() else _timestamp(value)


def _oidc_credential(token: str | None) -> Credential | None:
    # Decode only for refresh scheduling; the API server, not this client, validates the token.
    if not token or any(char in token for char in '=+/') or len(parts := token.split('.')) != 3:
        return None
    payload = parts[1]
    expiry = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4))).get('exp')
    return _bearer(token, float(expiry) if expiry is not None else None)


def _token_response(http: HTTPClient, url: str, data: dict, headers: dict) -> dict:
    with http.post(
        url, data=data, headers=headers, timeout=CREDENTIAL_TIMEOUT, proxies=_environment_proxies(url)
    ) as response:
        if response.status_code != 200:
            raise KubernetesConfigError(f'Credential endpoint returned HTTP {response.status_code}')
        return response.json()


def _google_credentials() -> tuple[str, datetime | None]:
    # The SDK's Application Default Credentials branch also requires optional google-auth.
    try:
        google_auth = import_module('google.auth')
        transport_error = import_module('google.auth.exceptions').TransportError
    except ImportError:
        raise ProviderConfigurationError('Kubernetes GCP Application Default Credentials require google-auth') from None
    http = _new_http({})

    def request(
        url: str,
        method: str = 'GET',
        body: bytes | None = None,
        headers: dict | None = None,
        timeout: float = CREDENTIAL_TIMEOUT,
        **kwargs: Any,
    ) -> Any:
        try:
            _validate_server_url(url, allow_query=True)
            send = {'GET': http.get, 'POST': http.post, 'PUT': http.put}[method.upper()]
            with send(url, data=body, headers=headers, timeout=timeout, proxies=_environment_proxies(url)) as response:
                return SimpleNamespace(status=response.status_code, data=response.content, headers=response.headers)
        except HTTPClientError:
            raise transport_error('Google credential endpoint is unreachable') from None

    try:
        credentials, _ = google_auth.default(
            scopes=['https://www.googleapis.com/auth/cloud-platform', 'https://www.googleapis.com/auth/userinfo.email'],
            request=request,
        )
        credentials.refresh(request)
        return credentials.token, credentials.expiry
    except Exception:
        # Authentication libraries may include signed requests or token responses in errors.
        raise KubernetesConfigError('Google Application Default Credentials refresh failed') from None
    finally:
        http.close()
