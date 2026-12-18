# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

"""TUF pointer-file downloader for the v2 repository format."""

from __future__ import annotations

import hashlib
import importlib.resources
import ipaddress
import json
import logging
import os
import posixpath
import re
import tempfile
from collections.abc import Mapping
from netrc import NetrcParseError, netrc
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, unquote, urljoin, urlsplit

import tuf
from tuf.ngclient import Updater, Urllib3Fetcher
from tuf.ngclient._internal.proxy import ProxyEnvironment
from tuf.ngclient.config import UpdaterConfig
from urllib3 import BaseHTTPResponse, PoolManager, ProxyManager, make_headers
from urllib3.util import parse_url
from urllib3.util.retry import Retry
from urllib3.util.url import Url

from .exceptions import (
    DigestMismatch,
    LengthMismatch,
    MalformedPointerError,
    MissingVersion,
    TargetNotFoundError,
)

logger = logging.getLogger(__name__)

V2_REPOSITORY_URL = "https://agent-integration-wheels.datadoghq.com"

# Applies only to the wheel GET; TUF metadata uses the fetcher's default socket timeout.
WHEEL_FETCH_TIMEOUT_SECONDS = 60

REQUIRED_POINTER_KEYS = ('digest', 'length', 'wheel_path')
V2_POINTER_TARGET_DELEGATION = 'wheelsmith'
V2_POINTER_TARGET_SCHEMA_VERSION = 'v1'
V2_POINTER_TARGET_PREFIX = f'{V2_POINTER_TARGET_DELEGATION}/{V2_POINTER_TARGET_SCHEMA_VERSION}'
SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')


RETRY = Retry(
    backoff_factor=1,
    raise_on_status=False,  # exhaustion still raises DownloadHTTPError with its status, not a bare urllib3 error
    respect_retry_after_header=False,  # a caller-controlled --repository could stall retries for hours otherwise
    status_forcelist=frozenset({429, *range(500, 600)}),  # respect_retry_after_header=False discards default 429
    total=3,
)


def _without_userinfo(url: SplitResult) -> str:
    if url.username is not None:
        return url._replace(netloc=url.netloc.rsplit('@', 1)[-1]).geturl()
    return url.geturl()


def split_repository_url(url: str) -> tuple[str, str | None]:
    """Separate authentication before passing repository URLs to TUF or logging them."""
    parsed = urlsplit(url)
    if parsed.username is not None:
        credentials = f'{unquote(parsed.username)}:{unquote(parsed.password or "")}'
        return _without_userinfo(parsed), make_headers(basic_auth=credentials)['authorization']

    if parsed.hostname is not None:
        configured = os.environ.get('NETRC')
        paths = (configured,) if configured else ('~/.netrc', '~/_netrc')
        for path in paths:
            try:
                hosts = netrc(os.path.expanduser(path)).hosts
            except FileNotFoundError:
                continue
            except (OSError, NetrcParseError, UnicodeError):
                break
            # Look up the configured host, not the netrc default entry or any redirect destination.
            if parsed.hostname in hosts:
                login, account, password = hosts[parsed.hostname]
                return url, make_headers(basic_auth=f'{login or account}:{password}')['authorization']
            break
    return url, None


def _origin(url: Url) -> tuple[str | None, str | None, int | None]:
    default_port = {'http': 80, 'https': 443}.get(url.scheme)
    return url.scheme, url.host, url.port if url.port is not None else default_port


def _bypass_host(host: str) -> str:
    if host.startswith('[') and host.endswith(']'):
        host = host[1:-1]
    return host.lower()


class DownloaderProxyEnvironment(ProxyEnvironment):
    def __init__(self, user_agent: str, repository_url: str | None, origin_authorization: str | None):
        super().__init__(headers={'User-Agent': user_agent})
        self._no_proxy_hosts = [_bypass_host(rule) for rule in self._no_proxy_hosts]
        self._repository_origin = _origin(parse_url(repository_url)) if repository_url is not None else None
        self._origin_authorization = origin_authorization

    def _proxy_for_url(self, url: Url) -> str | None:
        hostname = _bypass_host(url.host) if url.host is not None else None
        proxy = self._get_proxy(url.scheme, hostname)
        if proxy is None or hostname is None:
            return proxy

        try:
            address = ipaddress.IPv4Address(hostname)
        except ipaddress.AddressValueError:
            address = None
        for rule in self._no_proxy_hosts:
            if address is not None and '/' in rule:
                _, _, prefix = rule.partition('/')
                try:
                    if address in ipaddress.IPv4Network(rule, strict=not (prefix.isascii() and prefix.isdecimal())):
                        return None
                except ValueError:
                    continue
            elif address is None and ':' not in hostname and url.port is not None:
                host, sep, port = rule.rpartition(':')
                if sep and port == str(url.port) and (hostname == host or hostname.endswith(f'.{host}')):
                    return None
        return proxy

    def _manager_for_url(self, url: Url) -> PoolManager:
        proxy = self._proxy_for_url(url)
        if proxy not in self._pool_managers:
            if proxy is None:
                self._pool_managers[proxy] = PoolManager(**self._kw_args)
            else:
                parsed = urlsplit(proxy if '://' in proxy else f'http://{proxy}')
                proxy_url = _without_userinfo(parsed)
                username = unquote(parsed.username) if parsed.username is not None else None
                password = unquote(parsed.password or '') if username is not None else None
                if parsed.scheme in {'socks4', 'socks4a', 'socks5', 'socks5h'}:
                    # PySocks is installed in the Agent but is optional for direct and HTTP downloads.
                    from urllib3.contrib.socks import SOCKSProxyManager

                    self._pool_managers[proxy] = SOCKSProxyManager(
                        proxy_url, username=username, password=password, **self._kw_args
                    )
                else:
                    headers = make_headers(proxy_basic_auth=f'{username}:{password}') if username else None
                    self._pool_managers[proxy] = ProxyManager(proxy_url, proxy_headers=headers, **self._kw_args)
        return self._pool_managers[proxy]

    def request(self, method: str, url: str, **request_kw: Any) -> BaseHTTPResponse:  # noqa: ANN401
        retries = RETRY
        parsed = parse_url(url)
        if self._origin_authorization is not None and _origin(parsed) == self._repository_origin:
            request_kw['headers'] = {
                **self._kw_args['headers'],
                **request_kw.get('headers', {}),
                'Authorization': self._origin_authorization,
            }
        while True:
            manager = self._manager_for_url(parsed)
            response = manager.request(method, url, redirect=False, retries=retries, **request_kw)
            location = response.get_redirect_location()
            if not location:
                return response

            # Keep the budget remaining after any connection and status retries inside the pool.
            try:
                retries = (response.retries or retries).increment(method, url, response=response)
                # Only the original configured repository can supply credentials; ignore redirect userinfo.
                next_url = _without_userinfo(urlsplit(urljoin(url, location)))
                target = parse_url(next_url)
                if _origin(parsed) != _origin(target):
                    headers = request_kw.get('headers', {})
                    if headers:
                        request_kw['headers'] = {
                            key: value
                            for key, value in headers.items()
                            if key.lower() not in retries.remove_headers_on_redirect
                        }
                url, parsed = next_url, target
            finally:
                response.close()
                response.release_conn()


class RetryingUrllib3Fetcher(Urllib3Fetcher):
    """Urllib3Fetcher that retries transient 429/5xx and network errors."""

    def __init__(
        self, socket_timeout: int = 30, *, repository_url: str | None = None, origin_authorization: str | None = None
    ):
        super().__init__(socket_timeout=socket_timeout)
        # TUF has no retry or proxy-routing options. Extend its pinned proxy environment
        # without replacing the fetcher's TLS, timeout or streaming behavior.
        self._proxy_env = DownloaderProxyEnvironment(
            f'python-tuf/{tuf.__version__}', repository_url, origin_authorization
        )


class TUFPointerDownloader:
    """Downloads Datadog integration wheels from a v2 TUF repository."""

    def __init__(self, repository_url: str, disable_verification: bool = False):
        self._repository_url, self._origin_authorization = split_repository_url(repository_url.rstrip('/'))
        self._disable_verification = disable_verification

        if disable_verification:
            logger.warning('Running with TUF verification disabled. Integrity is protected only by TLS (HTTPS).')

    def _bootstrap_metadata_dir(self, metadata_dir: Path) -> None:
        dest = metadata_dir / 'root.json'
        metadata = importlib.resources.files('datadog_checks.downloader') / 'data' / 'v2' / 'metadata'
        dest.write_bytes((metadata / 'root.json').read_bytes())

    def _make_updater(self, metadata_dir: Path, target_dir: Path) -> Updater:
        return Updater(
            metadata_dir=str(metadata_dir),
            metadata_base_url=f'{self._repository_url}/metadata/',
            target_base_url=f'{self._repository_url}/targets/',
            target_dir=str(target_dir),
            config=UpdaterConfig(prefix_targets_with_hash=True),
            fetcher=RetryingUrllib3Fetcher(
                repository_url=self._repository_url, origin_authorization=self._origin_authorization
            ),
            # Use the root.json that _bootstrap_metadata_dir copied from the packaged data into metadata_dir.
            bootstrap=None,
        )

    @staticmethod
    def _target_path(project: str, version: str | None) -> str:
        name = version if version is not None else 'latest'
        return f'{V2_POINTER_TARGET_PREFIX}/{project}/{name}.json'

    @staticmethod
    def _wheel_filename(project: str, version: str) -> str:
        distribution = project.replace('-', '_')
        return f'{distribution}-{version}-py3-none-any.whl'

    def _direct_wheel_url(self, project: str, version: str) -> str:
        return f'{self._repository_url}/wheels/{project}/{self._wheel_filename(project, version)}'

    @staticmethod
    def _validate_pointer(project: str, pointer: dict) -> None:
        if not isinstance(pointer, Mapping):
            raise MalformedPointerError(project, 'pointer')

        for key in REQUIRED_POINTER_KEYS:
            if key not in pointer:
                raise MalformedPointerError(project, key)

        digest = pointer['digest']
        if not isinstance(digest, str) or not SHA256_HEX_RE.match(digest):
            raise MalformedPointerError(project, 'digest')

        length = pointer['length']
        if not isinstance(length, int) or isinstance(length, bool) or length < 0:
            raise MalformedPointerError(project, 'length')

        wheel_path = pointer['wheel_path']
        if not isinstance(wheel_path, str) or not wheel_path.startswith('/') or wheel_path.startswith('//'):
            raise MalformedPointerError(project, 'wheel_path')
        normalized = posixpath.normpath(wheel_path)
        if normalized != wheel_path:
            raise MalformedPointerError(project, 'wheel_path')

    @staticmethod
    def _verify_content(project: str, content: bytes, pointer: dict) -> None:
        if len(content) != pointer['length']:
            raise LengthMismatch(project, pointer['length'], len(content))
        actual_digest = hashlib.sha256(content).hexdigest()
        if actual_digest != pointer['digest']:
            raise DigestMismatch(project, pointer['digest'], actual_digest)

    def get_pointer(self, project: str, version: str | None = None) -> dict:
        """Return the pointer JSON for *project* at *version* (or 'latest' when None)."""
        with tempfile.TemporaryDirectory() as tmp:
            metadata_dir = Path(tmp) / 'metadata'
            target_dir = Path(tmp) / 'targets'
            metadata_dir.mkdir()
            target_dir.mkdir()

            target_path = self._target_path(project, version)
            self._bootstrap_metadata_dir(metadata_dir)
            updater = self._make_updater(metadata_dir, target_dir)
            updater.refresh()

            target_info = updater.get_targetinfo(target_path)
            if target_info is None:
                label = version if version is not None else 'latest stable'
                raise TargetNotFoundError(f'No TUF target for {project!r} version {label!r}')

            pointer_path = target_dir / target_path
            pointer_path.parent.mkdir(parents=True, exist_ok=True)
            updater.download_target(target_info, pointer_path)

            return json.loads(pointer_path.read_text(encoding='utf-8'))

    def download(self, project: str, version: str | None = None, dest_dir: Path | None = None) -> Path:
        """Download and verify the wheel for *project* at *version*; return its path."""
        if self._disable_verification:
            if version is None:
                raise MissingVersion('unsafe-disable-verification requires an explicit --version')
            wheel_url = self._direct_wheel_url(project, version)
            wheel_filename = self._wheel_filename(project, version)
            pointer: dict | None = None
        else:
            pointer = self.get_pointer(project, version)
            self._validate_pointer(project, pointer)
            wheel_url = self._repository_url + pointer['wheel_path']
            wheel_filename = Path(pointer['wheel_path']).name

        dest = (dest_dir or Path(tempfile.mkdtemp())) / wheel_filename

        logger.info('Downloading wheel from %s', wheel_url)
        fetcher = RetryingUrllib3Fetcher(
            socket_timeout=WHEEL_FETCH_TIMEOUT_SECONDS,
            repository_url=self._repository_url,
            origin_authorization=self._origin_authorization,
        )
        content = b''.join(fetcher.fetch(wheel_url))

        if pointer is not None:
            self._verify_content(project, content, pointer)

        dest.write_bytes(content)
        logger.info('Wrote %s to %s', wheel_filename, dest)
        return dest
