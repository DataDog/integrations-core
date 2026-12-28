# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import logging
import os
import re
import socket
import warnings
import weakref
from collections import ChainMap
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, closing, contextmanager, nullcontext
from copy import deepcopy
from functools import partial
from hashlib import sha256
from types import MethodType
from typing import TYPE_CHECKING, Any, Callable, cast
from urllib.parse import quote, urljoin, urlparse, urlsplit, urlunparse

import lazy_loader
import requests
from binary import KIBIBYTE
from requests import auth as requests_auth
from requests.exceptions import SSLError
from urllib3.exceptions import InsecureRequestWarning
from wrapt import ObjectProxy

from datadog_checks.base.agent import datadog_agent
from datadog_checks.base.config import is_affirmative
from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.utils import _http_utils

from . import requests_adapter
from .common import ensure_bytes, ensure_unicode
from .headers import get_default_headers, update_headers
from .headers import get_header as get_header_value
from .headers import set_header as set_header_value
from .http_exceptions import (
    HTTPClientInvalidURLError,
    HTTPClientLineTooLongError,
    HTTPClientRequestError,
    HTTPClientSSLError,
    HTTPCookieConflictError,
)
from .http_protocol import HTTPClient, HTTPRequestOptions, HTTPResponse
from .replay.constants import EnvVars
from .time import get_timestamp
from .tls import SUPPORTED_PROTOCOL_VERSIONS, TlsConfig, create_ssl_context, uses_boringssl_or_pyopenssl

if TYPE_CHECKING:
    from cryptography.x509 import Certificate

# See Performance Optimizations in this package's README.md.
requests_kerberos = lazy_loader.load('requests_kerberos')
requests_ntlm = lazy_loader.load('requests_ntlm')
requests_oauthlib = lazy_loader.load('requests_oauthlib')
requests_unixsocket = lazy_loader.load('requests_unixsocket')
jwt = lazy_loader.load('jwt')
ipaddress = lazy_loader.load('ipaddress')

# We log instead of emit warnings for unintentionally insecure HTTPS requests
warnings.simplefilter('ignore', InsecureRequestWarning)

LOGGER = logging.getLogger(__file__)

# The timeout should be slightly larger than a multiple of 3,
# which is the default TCP packet retransmission window. See:
# https://tools.ietf.org/html/rfc2988
DEFAULT_TIMEOUT = 10

DEFAULT_EXPIRATION = 300

# 16 KiB seems optimal, and is also the standard chunk size of the Bittorrent protocol:
# https://www.bittorrent.org/beps/bep_0003.html
DEFAULT_CHUNK_SIZE = 16

# `iter_lines` buffers a line until its end, so OpenMetrics checks limit lines (in KiB) to avoid buffering an unbounded
# response
OPENMETRICS_MAX_LINE_SIZE = 16384

STANDARD_FIELDS = {
    'allow_redirects': True,
    'auth_token': None,
    'auth_type': 'basic',
    'aws_host': None,
    'aws_region': None,
    'aws_service': None,
    'connect_timeout': None,
    'extra_headers': None,
    'headers': None,
    'kerberos_auth': None,
    'kerberos_cache': None,
    'kerberos_delegate': False,
    'kerberos_force_initiate': False,
    'kerberos_hostname': None,
    'kerberos_keytab': None,
    'kerberos_principal': None,
    'log_requests': False,
    'ntlm_domain': None,
    'password': None,
    'persist_connections': False,
    'proxy': None,
    'read_timeout': None,
    'request_size': DEFAULT_CHUNK_SIZE,
    'skip_proxy': False,
    'timeout': DEFAULT_TIMEOUT,
    'use_legacy_auth_encoding': True,
    'username': None,
    **TlsConfig().__dict__,  # This will include all TLS-related fields
}
# For any known legacy fields that may be widespread
DEFAULT_REMAPPED_FIELDS = {
    'kerberos': {'name': 'kerberos_auth'},
    # TODO: Remove in 6.13
    'no_proxy': {'name': 'skip_proxy'},
}
# `tls_intermediate_ca_certs` is forwarded so the AIA fetch session trusts any CA bundle the operator
# pre-configured in the instance, in case the issuer endpoint is signed by one of those roots.
AIA_TLS_CONFIG_FIELDS = frozenset(
    {'tls_ca_cert', 'tls_ciphers', 'tls_intermediate_ca_certs', 'tls_protocols_allowed', 'tls_validate_hostname'}
)
AIA_ALLOWED_SCHEMES = frozenset({'http', 'https'})
MAX_AIA_CERT_SIZE = 64 * 1024
MAX_AIA_REDIRECTS = 10
DEFAULT_AIA_CHASING_MAX_DEPTH = 5

PROXY_SETTINGS_DISABLED = {
    # This will instruct `requests` to ignore the `HTTP_PROXY`/`HTTPS_PROXY`
    # environment variables. If the proxy options `http`/`https` are missing
    # or are `None` then `requests` will use the aforementioned environment
    # variables, hence the need to set each to an empty string.
    'http': '',
    'https': '',
}

KERBEROS_STRATEGIES = {}

UDS_SCHEME = 'unix'


def load_x509_certificates(data: bytes) -> list[Certificate]:
    """Load one or more certificates from data that may be DER or PEM encoded.

    A CA Issuers URI conventionally serves a single DER-encoded certificate (the RFC 5280 convention),
    tried first here, but some issuers serve a PEM bundle containing multiple certificates instead (e.g.
    a cross-signed cert alongside its own issuer), so all certificates in the bundle are returned.
    """
    try:
        return [_http_utils.cryptography_x509_load_certificate(data)]
    except ValueError as der_error:
        try:
            return list(_http_utils.cryptography_x509_load_pem_certificates(data))
        except ValueError as pem_error:
            raise ValueError(
                f'not valid DER ({der_error}) or PEM ({pem_error}); first 32 bytes: {data[:32]!r}'
            ) from pem_error


def create_socket_connection(hostname, port=443, sock_type=socket.SOCK_STREAM, timeout=10):
    """See: https://github.com/python/cpython/blob/40ee9a3640d702bce127e9877c82a99ce817f0d1/Lib/socket.py#L691"""
    err = None
    try:
        for res in socket.getaddrinfo(hostname, port, 0, sock_type):
            af, socktype, proto, canonname, sa = res
            sock = None
            try:
                sock = socket.socket(af, socktype, proto)
                sock.settimeout(timeout)
                sock.connect(sa)
                # Break explicitly a reference cycle
                err = None
                return sock

            except socket.error as _:
                err = _
                if sock is not None:
                    sock.close()

        if err is not None:
            raise err
        else:
            raise socket.error('No valid addresses found, try checking your IPv6 connectivity')  # noqa: G
    except socket.gaierror as e:
        err_code, message = e.args
        if err_code == socket.EAI_NODATA or err_code == socket.EAI_NONAME:
            raise socket.error('Unable to resolve host, check your DNS: {}'.format(message))  # noqa: G

        raise


def get_tls_config_from_options(new_options):
    '''Extract TLS configuration from request options.'''
    tls_config = {}
    verify = new_options.get('verify')
    cert = new_options.get('cert')

    if isinstance(verify, str):
        tls_config["tls_verify"] = True
        tls_config["tls_ca_cert"] = verify
    elif isinstance(verify, bool):
        tls_config["tls_verify"] = verify
    elif verify is not None:
        raise TypeError(
            'Unexpected type for `verify` option. Expected bool or str, got {}.'.format(type(verify).__name__)
        )

    if isinstance(cert, str):
        tls_config["tls_cert"] = cert
    elif isinstance(cert, tuple) or isinstance(cert, list):
        if len(cert) != 2:
            raise TypeError(
                'Unexpected length for `cert` option. Expected a tuple of length 2, got {}.'.format(len(cert))
            )
        tls_config["tls_cert"] = cert[0]
        tls_config["tls_private_key"] = cert[1]
    elif cert is not None:
        raise TypeError('Unexpected type for `cert` option. Expected str or tuple, got {}.'.format(type(cert).__name__))
    return tls_config


class ProxiedOriginSSLError(SSLError):
    """Origin TLS failed on a route that direct issuer recovery cannot preserve."""


class ResponseLineTooLongError(ValueError):
    pass


def limit_line_size(
    response: requests.Response,
    max_line_size: int | None,
    error_type: type[ValueError] = ResponseLineTooLongError,
) -> None:
    """Make reading `response` raise `error_type` once a line is longer than `max_line_size` bytes."""
    if max_line_size is None:
        return

    raw = getattr(response, 'raw', None)
    # Don't overwrite test mocks or responses that are already limited
    if hasattr(raw, 'stream') and not isinstance(raw, LineCappedRawResponse):
        response.raw = LineCappedRawResponse(raw, max_line_size, error_type)


class LineCappedRawResponse(ObjectProxy):
    """
    Wraps a urllib3 response so that its decoded stream, which `requests` reads the body from, raises
    `error_type` once a line is longer than `max_line_size` bytes. Everything else is forwarded.
    """

    def __init__(self, raw: Any, max_line_size: int, error_type: type[ValueError] = ResponseLineTooLongError):
        super().__init__(raw)
        self._self_max_line_size = max_line_size
        self._self_error_type = error_type

    def stream(self, amt: int | None = 2**16, *args: Any, **kwargs: Any) -> Iterator[bytes]:
        """
        Yield the decoded body in chunks that each contain a line break, except possibly the last one. Raise
        `error_type` once a line is longer than `max_line_size` bytes.
        """
        # `amt` is the number of bytes read per chunk, 64 KiB by default (mirrors the urllib3 name)
        if amt is None or amt > self._self_max_line_size:
            amt = self._self_max_line_size

        line_size = 0
        # A byte buffer rather than a list of chunks, because endpoints can send many tiny chunks
        buffer = bytearray()
        for chunk in self.__wrapped__.stream(amt, *args, **kwargs):
            newline = chunk.find(b'\n')
            first_line_size = line_size + (len(chunk) if newline < 0 else newline)
            if first_line_size > self._self_max_line_size:
                raise self._self_error_type(f'Response contains a line longer than {self._self_max_line_size} bytes')
            line_size = first_line_size if newline < 0 else len(chunk) - chunk.rfind(b'\n') - 1
            if newline < 0:
                buffer += chunk
            elif buffer:
                buffer += chunk
                yield bytes(buffer)
                buffer.clear()
            else:
                yield chunk
        if buffer:
            yield bytes(buffer)


class ResponseWrapper(ObjectProxy):
    def __init__(self, response, default_chunk_size, max_line_size: int | None = None):
        super(ResponseWrapper, self).__init__(response)

        # See https://github.com/psf/requests/pull/5942
        self.__default_chunk_size = default_chunk_size
        self.__max_line_size = max_line_size

    def iter_content(self, chunk_size=None, decode_unicode=False):
        if chunk_size is None:
            chunk_size = self.__default_chunk_size

        return self.__wrapped__.iter_content(chunk_size=chunk_size, decode_unicode=decode_unicode)

    def iter_lines(self, chunk_size=None, decode_unicode=False, delimiter=None):
        if chunk_size is None:
            chunk_size = self.__default_chunk_size

        # Not implemented yet for custom delimiters, which no check uses
        if delimiter is None and self.__max_line_size is not None:
            limit_line_size(self.__wrapped__, self.__max_line_size)

        return self.__wrapped__.iter_lines(chunk_size=chunk_size, decode_unicode=decode_unicode, delimiter=delimiter)

    def __enter__(self):
        return self


def _der_to_pem(der_cert: bytes) -> str:
    return (
        _http_utils.cryptography_x509_load_certificate(der_cert)
        .public_bytes(_http_utils.cryptography_serialization.Encoding.PEM)
        .decode('utf-8')
    )


def _get_aia_tls_config(tls_config: Mapping[str, object] | None, tls_verify: bool) -> dict[str, object]:
    # Keep trust/negotiation settings, but never auth, client certs, or session state.
    config = {
        key: value for key, value in (tls_config or {}).items() if key in AIA_TLS_CONFIG_FIELDS and value is not None
    }
    config['tls_verify'] = tls_verify
    return config


def _is_safe_aia_url(uri: str, logger: logging.Logger | logging.LoggerAdapter) -> bool:
    # Restrict to http(s); private/internal hosts are allowed since AIA endpoints may live on internal PKI.
    scheme = urlparse(uri).scheme
    if scheme not in AIA_ALLOWED_SCHEMES:
        logger.debug('Skipping intermediate certificate URI with unsupported scheme: `%s`', uri)
        return False
    return True


def _read_capped_content(
    response: HTTPResponse, uri: str, logger: logging.Logger | logging.LoggerAdapter
) -> bytes | None:
    chunks = []
    total = 0
    for chunk in response.iter_content(8192):
        total += len(chunk)
        if total > MAX_AIA_CERT_SIZE:
            logger.debug('Intermediate certificate from `%s` exceeds %d bytes, skipping', uri, MAX_AIA_CERT_SIZE)
            return None
        chunks.append(chunk)
    return b''.join(chunks)


def _fetch_aia_content(
    session: HTTPClient,
    uri: str,
    request_options: HTTPRequestOptions,
    logger: logging.Logger | logging.LoggerAdapter,
    *,
    allow_redirects: object,
) -> bytes | None:
    follow_redirects = is_affirmative(allow_redirects)
    redirect_count = 0

    while _is_safe_aia_url(uri, logger):
        response = session.get(uri, **request_options)
        try:
            if response.status_code in (301, 302, 303, 307, 308) and 'location' in response.headers:
                if not follow_redirects:
                    return None

                location = response.headers.get('location')
                if (
                    not location
                    or not location.isascii()
                    or not location.isprintable()
                    or any(character.isspace() for character in location)
                ):
                    logger.debug(
                        'Skipping intermediate certificate redirect from `%s` with invalid Location header', uri
                    )
                    return None
                if redirect_count >= MAX_AIA_REDIRECTS:
                    raise HTTPClientRequestError(f'Exceeded {MAX_AIA_REDIRECTS} redirects.', response=response)
                uri = urljoin(uri, location)
                redirect_count += 1
                continue

            response.raise_for_status()
            if not 200 <= response.status_code < 300:
                return None
            return _read_capped_content(response, uri, logger)
        finally:
            response.close()

    return None


def fetch_intermediate_cert(
    uri: str,
    logger: logging.Logger | logging.LoggerAdapter,
    tls_config: Mapping[str, object] | None = None,
    request_options: Mapping[str, object] | None = None,
    *,
    backend: str = 'requests',
) -> bytes | None:
    if not _is_safe_aia_url(uri, logger):
        return None

    request_options = request_options or {}
    allow_redirects = request_options.get('allow_redirects', True)
    options: HTTPRequestOptions = {'allow_redirects': False, 'stream': True}
    # Carry over proxy and timeout settings, but never auth or client certificates.
    if 'proxies' in request_options:
        options['proxies'] = cast('Mapping[str, str] | None', request_options['proxies'])
    if 'timeout' in request_options:
        options['timeout'] = cast('float | tuple[float, float] | None', request_options['timeout'])

    def fetch(tls_verify: bool) -> bytes | None:
        with closing(_aia_fetch_session(tls_config, tls_verify, logger, backend=backend)) as client:
            return _fetch_aia_content(client, uri, options, logger, allow_redirects=allow_redirects)

    # Verified attempt first; only retry without verification on TLS failures.
    try:
        return fetch(True)
    except HTTPClientSSLError as e:
        logger.debug('Error fetching intermediate certificate from `%s` (tls_verify=True): %s', uri, e)
    except Exception as e:
        logger.error('Error fetching intermediate certificate from `%s`: %s', uri, e)
        return None

    try:
        return fetch(False)
    except Exception as e:
        logger.error('Error fetching intermediate certificate from `%s` after TLS fallback: %s', uri, e)
        return None


def _aia_fetch_session(
    tls_config: Mapping[str, object] | None,
    tls_verify: bool,
    logger: logging.Logger | logging.LoggerAdapter,
    *,
    backend: str,
) -> HTTPClient:
    # An issuer download must not start its own issuer lookup.
    return create_http_client(
        _get_aia_tls_config(tls_config, tls_verify),
        {},
        logger=logger,
        agnostic=True,
        backend=backend,
        aia_chasing_max_depth=0,
    )


def suppress_default_auth(request):
    """Truthy no-op requests auth callable that leaves the prepared request unchanged."""
    return request


def _rebuild_auth_without_netrc(
    session: requests.Session, prepared_request: requests.PreparedRequest, response: requests.Response
) -> None:
    original_request = response.request
    assert original_request is not None
    # Preserve Requests' cross-host credential stripping while deliberately omitting its .netrc lookup.
    if 'Authorization' in prepared_request.headers and session.should_strip_auth(
        original_request.url, prepared_request.url
    ):
        del prepared_request.headers['Authorization']


def _suppress_netrc_auth(session: requests.Session) -> None:
    session.rebuild_auth = MethodType(_rebuild_auth_without_netrc, session)


class UnixSocketRedirectError(requests.exceptions.InvalidSchema):
    """Raised when a request to a network URL is redirected to a Unix socket URL."""


def _is_network_to_uds_redirect(target: str, source_url: str) -> bool:
    try:
        return is_uds_url(target) and not is_uds_url(source_url)
    except ValueError:
        # Requests raises the same parsing error itself, after it has released the redirect response.
        return False


def _get_redirect_target_blocking_uds(session: requests.Session, response: requests.Response) -> str | None:
    target = requests.Session.get_redirect_target(session, response)
    # Every session mounts the UDS adapter, so a network server could otherwise redirect a request into a local
    # socket such as the container runtime's API. The message omits both URLs, which may carry credentials.
    if target and _is_network_to_uds_redirect(target, response.request.url):
        raise UnixSocketRedirectError('Refusing to follow a redirect to a Unix socket URL', response=response)
    return target


def _resolve_redirects_blocking_uds(
    session: requests.Session, response: requests.Response, request: requests.PreparedRequest, *args, **kwargs
) -> Iterator[requests.Response | requests.PreparedRequest]:
    try:
        yield from requests.Session.resolve_redirects(session, response, request, *args, **kwargs)
    except UnixSocketRedirectError as e:
        # With redirects disabled, Session.send still peeks at the next hop to populate `response.next` without
        # sending it, so the 3xx response is returned to the caller and must stay readable.
        if kwargs.get('yield_requests'):
            return
        # The refusal is raised before Requests consumes and closes the redirect response, so close it here
        # rather than holding its connection until garbage collection. It is detached first because the
        # unread, closed 3xx response would otherwise surface as the error's response.
        refused_response, e.response = e.response, None
        refused_response.close()
        raise


def _refuse_uds_redirects(session: requests.Session) -> None:
    # Bind through a weak reference: a bound method stored on the session would form a reference cycle, keeping
    # every per-request session and its connection pools alive until cyclic garbage collection runs.
    session_ref = weakref.proxy(session)
    session.get_redirect_target = partial(_get_redirect_target_blocking_uds, session_ref)
    session.resolve_redirects = partial(_resolve_redirects_blocking_uds, session_ref)


class RequestsWrapper(object):
    _backend = 'requests'

    __slots__ = (
        '_agnostic',
        '_auth_token_validator',
        '_session',
        '_trust_env',
        '_https_adapters',
        '_tls_server_name',
        '_tls_verify_proxy',
        '_tls_client_cert_error',
        '_tls_server_fingerprint',
        'tls_use_host_header',
        'ignore_tls_warning',
        'log_requests',
        'logger',
        'no_proxy_uris',
        'options',
        'persist_connections',
        'request_hooks',
        'auth_token_handler',
        'request_size',
        'max_line_size',
        'tls_protocols_allowed',
        'aia_chasing_max_depth',
        'tls_config',
    )

    def __init__(
        self,
        instance,
        init_config,
        remapper=None,
        logger=None,
        session=None,
        *,
        agnostic=False,
        aia_chasing_max_depth: int = DEFAULT_AIA_CHASING_MAX_DEPTH,
        tls_server_name: str | None = None,
        tls_verify_proxy: bool = False,
        tls_client_cert_error: type[Exception] | None = None,
        tls_server_fingerprint: str | None = None,
        auth_token_validator: Callable[[Any], None] | None = None,
    ):
        if tls_server_fingerprint is not None and not re.fullmatch(r'[0-9a-fA-F]{40}', tls_server_fingerprint):
            raise ValueError('TLS server fingerprint must contain 40 hexadecimal digits')
        self._tls_server_fingerprint = tls_server_fingerprint
        self._agnostic = agnostic
        self._tls_server_name = tls_server_name
        self._tls_verify_proxy = tls_verify_proxy
        self._tls_client_cert_error = tls_client_cert_error
        self.logger = logger or LOGGER
        default_fields = dict(STANDARD_FIELDS)

        # Update the default behavior for global settings
        default_fields['log_requests'] = init_config.get('log_requests', default_fields['log_requests'])
        default_fields['skip_proxy'] = init_config.get('skip_proxy', default_fields['skip_proxy'])
        default_fields['timeout'] = init_config.get('timeout', default_fields['timeout'])
        default_fields['tls_ignore_warning'] = init_config.get(
            'tls_ignore_warning', default_fields['tls_ignore_warning']
        )

        # Populate with the default values
        config = {field: instance.get(field, value) for field, value in default_fields.items()}

        # Support non-standard (usually legacy) configurations, for example:
        # {
        #     'disable_ssl_validation': {
        #         'name': 'tls_verify',
        #         'default': False,
        #         'invert': True,
        #     },
        #     ...
        # }
        if remapper is None:
            remapper = {}

        remapper.update(DEFAULT_REMAPPED_FIELDS)

        for remapped_field, data in remapper.items():
            field = data.get('name')

            # Ignore fields we don't recognize
            if field not in STANDARD_FIELDS:
                continue

            # Ignore remapped fields if the standard one is already used
            if field in instance:
                continue

            # Invert default booleans if need be
            default = default_fields[field]
            if data.get('invert'):
                default = not default

            # Get value, with a possible default
            value = instance.get(remapped_field, data.get('default', default))

            # Invert booleans if need be
            if data.get('invert'):
                value = not is_affirmative(value)

            config[field] = value

        # https://requests.readthedocs.io/en/latest/user/advanced/#timeouts
        connect_timeout = read_timeout = float(config['timeout'])
        if config['connect_timeout'] is not None:
            connect_timeout = float(config['connect_timeout'])

        if config['read_timeout'] is not None:
            read_timeout = float(config['read_timeout'])

        # https://requests.readthedocs.io/en/latest/user/quickstart/#custom-headers
        # https://requests.readthedocs.io/en/latest/user/advanced/#header-ordering
        headers = get_default_headers()
        if config['headers']:
            headers.clear()
            update_headers(headers, config['headers'])

        if config['extra_headers']:
            update_headers(headers, config['extra_headers'])

        # https://toolbelt.readthedocs.io/en/latest/adapters.html#hostheaderssladapter
        self.tls_use_host_header = is_affirmative(config['tls_use_host_header']) and 'Host' in headers

        # https://requests.readthedocs.io/en/latest/user/authentication/
        auth_type = config['auth_type'].lower()
        if auth_type not in AUTH_TYPES:
            self.logger.warning('auth_type %s is not supported, defaulting to basic', auth_type)
            auth_type = 'basic'

        if auth_type == 'basic':
            if config['kerberos_auth']:
                self.logger.warning(
                    'The ability to use Kerberos auth without explicitly setting auth_type to '
                    '`kerberos` is deprecated and will be removed in Agent 8'
                )
                auth_type = 'kerberos'
            elif config['ntlm_domain']:
                self.logger.warning(
                    'The ability to use NTLM auth without explicitly setting auth_type to '
                    '`ntlm` is deprecated and will be removed in Agent 8'
                )
                auth_type = 'ntlm'

        auth = AUTH_TYPES[auth_type](config)

        allow_redirects = is_affirmative(config['allow_redirects'])

        # For TLS verification, we now rely on the TLS context wrapper
        # but still need to set verify for requests compatibility
        verify = True
        if isinstance(config['tls_ca_cert'], str):
            verify = config['tls_ca_cert']
        elif not is_affirmative(config['tls_verify']):
            verify = False

        # https://requests.readthedocs.io/en/latest/user/advanced/#client-side-certificates
        cert = None
        if isinstance(config['tls_cert'], str):
            if isinstance(config['tls_private_key'], str):
                cert = (config['tls_cert'], config['tls_private_key'])
            else:
                cert = config['tls_cert']

        # https://requests.readthedocs.io/en/latest/user/advanced/#proxies
        no_proxy_uris = None
        if is_affirmative(config['skip_proxy']):
            proxies = PROXY_SETTINGS_DISABLED.copy()
        else:
            # Order of precedence is:
            # 1. instance
            # 2. init_config
            # 3. agent config
            proxies = config['proxy'] or init_config.get('proxy')

            # TODO: Deprecate this flag now that we support skip_proxy in init_config
            if not proxies and is_affirmative(init_config.get('use_agent_proxy', True)):
                proxies = datadog_agent.get_config('proxy')

            if proxies:
                proxies = proxies.copy()

                # TODO: Pass `no_proxy` directly to `requests` once this issue is fixed:
                # https://github.com/psf/requests/issues/5000
                if 'no_proxy' in proxies:
                    no_proxy_uris = proxies.pop('no_proxy')

                    if isinstance(no_proxy_uris, str):
                        no_proxy_uris = no_proxy_uris.replace(';', ',').split(',')
            else:
                proxies = None

        # Default options
        self.options = {
            'auth': auth,
            'cert': cert,
            'headers': headers,
            'proxies': proxies,
            'timeout': (connect_timeout, read_timeout),
            'verify': verify,
            'allow_redirects': allow_redirects,
        }

        # For manual parsing until `requests` properly handles `no_proxy`
        self.no_proxy_uris = no_proxy_uris

        # Ignore warnings for lack of SSL validation
        self.ignore_tls_warning = is_affirmative(config['tls_ignore_warning'])

        self.request_size = int(float(config['request_size']) * KIBIBYTE)
        # Set in bytes by checks that limit the size of lines read with `iter_lines`
        self.max_line_size: int | None = None

        self.aia_chasing_max_depth = aia_chasing_max_depth

        self.tls_protocols_allowed = []
        for protocol in config['tls_protocols_allowed']:
            if protocol in SUPPORTED_PROTOCOL_VERSIONS:
                self.tls_protocols_allowed.append(protocol)
            else:
                self.logger.warning('Unknown protocol `%s` configured, ignoring it.', protocol)

        # For connection and cookie persistence, if desired. See:
        # https://en.wikipedia.org/wiki/HTTP_persistent_connection#Advantages
        # https://requests.readthedocs.io/en/latest/user/advanced/#session-objects
        # https://requests.readthedocs.io/en/latest/user/advanced/#keep-alive
        self.persist_connections = self.tls_use_host_header or is_affirmative(config['persist_connections'])
        self._session = session

        # Match an injected session's trust_env; otherwise use the requests default.
        self._trust_env = getattr(session, 'trust_env', True) if session is not None else True

        # Whether or not to log request information like method and url
        self.log_requests = is_affirmative(config['log_requests'])

        # Set up any auth token handlers
        if config['auth_token'] is not None:
            self.auth_token_handler = create_auth_token_handler(config['auth_token'])
        else:
            self.auth_token_handler = None

        # Runs right before the auth token is first read: by then the Agent has assigned the check's config
        # provider, which is not yet known when the client is built in `__init__`. Cleared only after it
        # passes, so a rejected token is validated again, never read, on the next request. It receives the
        # resolved value, which a remapper can supply from another field or a default.
        if auth_token_validator is not None and config['auth_token'] is not None:
            self._auth_token_validator = partial(auth_token_validator, config['auth_token'])
        else:
            self._auth_token_validator = None

        # Context managers that should wrap all requests
        self.request_hooks = []

        if config['kerberos_keytab']:
            self.request_hooks.append(lambda: handle_kerberos_keytab(config['kerberos_keytab']))
        if config['kerberos_cache']:
            self.request_hooks.append(lambda: handle_kerberos_cache(config['kerberos_cache']))

        self.tls_config = {key: value for key, value in config.items() if key.startswith('tls_')}
        self._https_adapters = {}

    @property
    def trust_env(self) -> bool:
        """Whether the client trusts environment config (proxies, auth, CA bundles)."""
        return self._trust_env

    @trust_env.setter
    def trust_env(self, value: bool) -> None:
        self._trust_env = value
        if self._session is not None:
            self._session.trust_env = value

    def close(self) -> None:
        """Close connections and discard cookies; the next request rebuilds a default session."""
        if self._session is not None:
            self._session.close()
            self._session = None

        # Adapters own the connection pools and outlive the session, which closes only what it has mounted.
        for adapter in self._https_adapters.values():
            adapter.close()

    @property
    def cookies(self) -> requests_adapter.RequestsCookies:
        # Built per access: storing it would create a reference cycle through the lambda, delaying `__del__`.
        return requests_adapter.RequestsCookies(lambda: self.session.cookies)

    def get_cookie(self, name: str, default: str | None = None) -> str | None:
        """Deprecated: use `cookies.get`, which reports ambiguous matches."""
        try:
            return self.cookies.get(name, default)
        except HTTPCookieConflictError:
            return default

    def should_bypass_proxy(self, url: str) -> bool:
        """Whether url should bypass any configured proxy under the client's no_proxy rules."""
        return should_bypass_proxy(url, self.no_proxy_uris or [])

    def get_header(self, name: str, default: str | None = None) -> str | None:
        return get_header_value(self.options['headers'], name, default)

    def set_header(self, name: str, value: str) -> None:
        set_header_value(self.options['headers'], name, value)

    def disable_auth(self) -> None:
        """Suppress configured `auth` and .netrc credentials, preserving other environment settings.

        Does not suppress `auth_token` handling or an `Authorization` entry in `headers`.
        """
        self.options['auth'] = suppress_default_auth
        if self._session is not None:
            self._session.auth = suppress_default_auth
            _suppress_netrc_auth(self._session)

    def get(self, url, **options):
        return self._request('get', url, options)

    def post(self, url, **options):
        return self._request('post', url, options)

    def head(self, url, **options):
        return self._request('head', url, options)

    def put(self, url, **options):
        return self._request('put', url, options)

    def patch(self, url, **options):
        return self._request('patch', url, options)

    def delete(self, url, **options):
        return self._request('delete', url, options)

    def options_method(self, url, **options):
        return self._request('options', url, options)

    def _request(self, method, url, options):
        pinned = self._tls_server_fingerprint is not None
        if pinned:
            if not url.startswith('https://'):
                raise HTTPClientInvalidURLError('A pinned TLS request requires HTTPS')
            if self.auth_token_handler is not None:
                raise HTTPClientRequestError('A pinned TLS request cannot use a separate auth token handler')
            if options.get('cert') is not None or any(
                self.tls_config.get(key) is not None
                for key in ('tls_cert', 'tls_private_key', 'tls_private_key_password')
            ):
                raise HTTPClientRequestError('A pinned TLS request cannot use a client certificate or private key')
            # Keep credential-bearing requests on the direct pinned connection only.
            options.update(allow_redirects=False, proxies={}, persist=False)
        if self.log_requests:
            self.logger.debug('Sending %s request to %s', method.upper(), url)

        if self.no_proxy_uris and should_bypass_proxy(url, self.no_proxy_uris):
            options.setdefault('proxies', PROXY_SETTINGS_DISABLED)

        persist = options.pop('persist', None)
        if persist is None:
            persist = self.persist_connections

        new_options = ChainMap(options, self.options)

        # Classify the scheme after stripping leading whitespace, as request preparation does.
        scheme = urlsplit(url.lstrip()).scheme if self._backend == 'httpx2' else None
        is_https = url.startswith('https') if scheme is None else scheme == 'https'
        if is_https and not self.ignore_tls_warning and not new_options['verify']:
            self.logger.debug('An unverified HTTPS request is being made to %s', url)

        extra_headers = options.pop('extra_headers', None)

        if is_uds_url(url):
            persist = True  # UDS support is only enabled on the shared session.
            url = quote_uds_url(url)

        self.handle_auth_token(method=method, url=url, default_options=self.options)
        request_options = self._with_extra_headers(new_options, extra_headers)

        with ExitStack() as stack:
            for hook in self.request_hooks:
                stack.enter_context(hook())

            session = self.session if persist else self._create_session()
            if pinned:
                stack.callback(session.close)
                session.trust_env = False
                session.proxies = {}
            # Managed httpx2 adapters ignore send-time verify/cert, including on a redirect to HTTPS.
            if is_https or (scheme in ('http', UDS_SCHEME) and request_options['allow_redirects']):
                self._mount_https_adapter(session, ChainMap(get_tls_config_from_options(new_options), self.tls_config))
            request_method = getattr(session, method)

            if self.auth_token_handler:
                try:
                    response = self.make_request_aia_chasing(request_method, method, url, request_options, persist)
                    response.raise_for_status()
                except Exception as e:
                    self.logger.debug('Renewing auth token, as an error occurred: %s', e)
                    self.handle_auth_token(method=method, url=url, default_options=self.options, error=str(e))
                    request_options = self._with_extra_headers(new_options, extra_headers)
                    response = self.make_request_aia_chasing(request_method, method, url, request_options, persist)
            else:
                response = self.make_request_aia_chasing(request_method, method, url, request_options, persist)

            if self._agnostic:
                # The adapter hides the raw stream from later limit_line_size calls, so cap every read here
                limit_line_size(response, self.max_line_size, HTTPClientLineTooLongError)
                return requests_adapter.RequestsResponseAdapter(response, self.request_size)
            return ResponseWrapper(response, self.request_size, self.max_line_size)

    @staticmethod
    def _with_extra_headers(options: ChainMap[str, Any], extra_headers: Mapping[str, str] | None) -> ChainMap[str, Any]:
        # Merge at send time, because the auth token writer updates the default headers in place.
        if extra_headers is None:
            return options
        headers = options['headers'].copy()
        headers.update(extra_headers)
        return options.new_child({'headers': headers})

    def _translate_errors(self) -> AbstractContextManager[None]:
        """Raise backend-neutral errors in agnostic mode, and requests errors unchanged otherwise."""
        return requests_adapter.translate_http_errors() if self._agnostic else nullcontext()

    def make_request_aia_chasing(self, request_method, method, url, new_options, persist):
        with self._translate_errors():
            try:
                response = request_method(url, **new_options)
            except SSLError as e:
                if (
                    isinstance(e, ProxiedOriginSSLError)
                    or self._tls_server_fingerprint is not None
                    or self.aia_chasing_max_depth <= 0
                ):
                    raise e
                if (
                    self._backend == 'httpx2'
                    and not persist
                    and new_options['allow_redirects']
                    and urlsplit(url.lstrip()).scheme == 'http'
                ):
                    # A fresh session would not reapply the per-call TLS policy for the redirect.
                    raise
                self.logger.debug(
                    'AIA chasing: request to `%s` failed with an SSLError (%s); attempting to recover missing '
                    'intermediate certificate(s)',
                    url,
                    e,
                )
                # fetch the intermediate certs
                parsed_url = urlparse(url)
                hostname = parsed_url.hostname
                port = parsed_url.port
                certs = self.fetch_intermediate_certs(hostname, port)
                if not certs:
                    self.logger.error(
                        'AIA chasing: no intermediate certificate(s) could be recovered for `%s`; raising the '
                        'original SSLError',
                        url,
                    )
                    raise e
                self.logger.debug(
                    'AIA chasing: recovered %d intermediate certificate(s) for `%s`; retrying the request',
                    len(certs),
                    url,
                )
                session = self.session if persist else self._create_session()
                if parsed_url.scheme == "https":
                    tls_config = self.tls_config
                    if self._backend == 'httpx2':
                        tls_config = ChainMap(get_tls_config_from_options(new_options), tls_config)
                    self._mount_https_adapter(session, ChainMap({'tls_intermediate_ca_certs': certs}, tls_config))
                request_method = getattr(session, method)
                try:
                    response = request_method(url, **new_options)
                except SSLError:
                    self.logger.error(
                        'AIA chasing: request to `%s` still failed after mounting %d recovered intermediate '
                        'certificate(s); the certificate chain is still incomplete',
                        url,
                        len(certs),
                    )
                    raise
            return response

    def fetch_intermediate_certs(self, hostname, port=443):
        # TODO: prefer stdlib implementation when available, see https://bugs.python.org/issue18617
        certs = []

        try:
            sock = create_socket_connection(hostname, port)
        except Exception as e:
            self.logger.error(
                'AIA chasing: error occurred while connecting to `%s:%s` to discover intermediate certificates: %s',
                hostname,
                port,
                e,
            )
            return certs

        with sock:
            try:
                context = create_ssl_context(ChainMap({'tls_verify': False}, self.tls_config))

                with context.wrap_socket(sock, server_hostname=hostname) as secure_sock:
                    der_cert = secure_sock.getpeercert(binary_form=True)
                    protocol_version = secure_sock.version()
                    if protocol_version and protocol_version not in self.tls_protocols_allowed:
                        raise Exception(
                            'Protocol version `{}` not in the allowed list {}'.format(
                                protocol_version, self.tls_protocols_allowed
                            )
                        )
            except Exception as e:
                self.logger.error(
                    'AIA chasing: error occurred while getting cert from `%s:%s` to discover intermediate '
                    'certificates: %s',
                    hostname,
                    port,
                    e,
                )
                return certs

        self.load_intermediate_certs(der_cert, certs)
        return certs

    def load_intermediate_certs(self, der_cert, certs, visited_cert_ids=None, max_depth=None):
        """
        Fetch missing intermediate certs via Authority Information Access (AIA) chasing.

        https://tools.ietf.org/html/rfc3280#section-4.2.2.1
        https://tools.ietf.org/html/rfc5280#section-5.2.7

        A CA Issuers URI conventionally serves a single DER-encoded certificate, but some issuers serve a
        PEM bundle containing multiple certificates (e.g. a cross-signed cert alongside its own issuer).
        All certificates discovered are appended to `certs` (as PEM strings), but AIA chasing continues
        for a given certificate only if its issuer isn't already among the certs collected so far, to
        avoid redundant network fetches.
        """
        if visited_cert_ids is None:
            visited_cert_ids = set()
        if max_depth is None:
            max_depth = self.aia_chasing_max_depth
        if max_depth <= 0:
            return certs

        cert_id = sha256(der_cert).digest()
        if cert_id in visited_cert_ids:
            return certs
        visited_cert_ids.add(cert_id)

        try:
            cert_objects = load_x509_certificates(der_cert)
        except Exception as e:
            self.logger.error('AIA chasing: error while deserializing the peer certificate: %s', e)
            return certs

        known_subjects = {load_x509_certificates(pem_cert.encode('ascii'))[0].subject for pem_cert in certs}
        for cert in cert_objects:
            self._chase_certificate_issuer(cert, certs, known_subjects, visited_cert_ids, max_depth)
        return certs

    def _chase_certificate_issuer(self, cert, certs, known_subjects, visited_cert_ids, max_depth):
        if cert.issuer in known_subjects:
            return  # issuer already available; no need to fetch it again

        try:
            authority_information_access = cert.extensions.get_extension_for_oid(
                _http_utils.cryptography_x509_ExtensionOID.AUTHORITY_INFORMATION_ACCESS
            )
        except _http_utils.cryptography_x509_ExtensionNotFound:
            self.logger.debug(
                'AIA chasing: no Authority Information Access extension found on `%s`; its issuer cannot be discovered',
                cert.subject.rfc4514_string(),
            )
            return

        for access_description in authority_information_access.value:
            if (
                access_description.access_method
                != _http_utils.cryptography_x509_AuthorityInformationAccessOID.CA_ISSUERS
            ):
                continue

            uri = access_description.access_location.value
            intermediate_certs = fetch_intermediate_cert(
                uri, self.logger, self.tls_config, self.options, backend=self._backend
            )
            if intermediate_certs is None:
                continue

            try:
                fetched_certs = load_x509_certificates(intermediate_certs)
            except Exception as e:
                # Best-effort: skip this issuer and keep trying the rest rather than aborting the whole
                # chase. A partial chain may still be enough to complete verification; if it isn't, the
                # retry in `make_request_aia_chasing` fails with a fresh SSLError raised by that retry.
                self.logger.error(
                    'AIA chasing: error while deserializing the certificate fetched from `%s`: %s', uri, e
                )
                continue

            for fetched_cert in fetched_certs:
                if fetched_cert.subject in known_subjects:
                    continue  # already have this certificate
                pem_cert = fetched_cert.public_bytes(_http_utils.cryptography_serialization.Encoding.PEM).decode(
                    'ascii'
                )
                certs.append(pem_cert)
                known_subjects.add(fetched_cert.subject)

            self.load_intermediate_certs(intermediate_certs, certs, visited_cert_ids, max_depth - 1)

    def _create_session(self):
        """
        Initializes requests.Session and configures it with a UDS Adapter and options coming from user's config.

        Callers can override the HTTPS adapter to apply origin TLS settings.
        """
        session = requests.Session()
        self._configure_adapters(session)
        if self.options['auth'] is suppress_default_auth:
            _suppress_netrc_auth(session)
        _refuse_uds_redirects(session)

        # Options cannot be passed to the requests.Session init method
        # but can be set as attributes on an initialized Session instance.
        for option, value in self.options.items():
            setattr(session, option, value)
        session.trust_env = self._trust_env
        return session

    def _configure_adapters(self, session: requests.Session) -> None:
        if self._tls_verify_proxy:
            session.mount('http://', requests_adapter.HTTPSProxyTLSAdapter())
            session.mount('https://', requests_adapter.HTTPSProxyTLSAdapter())
        # See: https://github.com/msabramo/requests-unixsocket
        session.mount(f'{UDS_SCHEME}://', requests_unixsocket.UnixAdapter())

    @property
    def session(self):
        if self._session is None:
            # Create a new session if it doesn't exist and mount default HTTPS adapter.
            self._session = self._create_session()
            self._mount_https_adapter(self._session, self.tls_config)
        return self._session

    def handle_auth_token(self, **request):
        if self.auth_token_handler is not None:
            if self._auth_token_validator is not None:
                self._auth_token_validator()
                # The config cannot change, so one successful validation covers every later read.
                self._auth_token_validator = None
            with self._translate_errors():
                self.auth_token_handler.poll(**request)

    def __del__(self):  # no cov
        try:
            self._session.close()
        except AttributeError:
            # A persistent connection was never used or an error occurred during instantiation
            # before _session was ever defined (since __del__ executes even if __init__ fails).
            pass

    def _mount_https_adapter(self, session, tls_config):
        # Reuse existing adapter if it matches the TLS config
        tls_config_key = TlsConfig(**tls_config)
        if tls_config_key not in self._https_adapters:
            self._https_adapters[tls_config_key] = self._create_https_adapter(tls_config)

        session.mount('https://', self._https_adapters[tls_config_key])

    def _create_https_adapter(self, tls_config: Mapping[str, Any]) -> requests.adapters.HTTPAdapter:
        return requests_adapter.create_https_adapter(
            tls_config,
            use_host_header=self.tls_use_host_header,
            server_name=self._tls_server_name,
            verify_proxy=self._tls_verify_proxy,
            client_cert_error=self._tls_client_cert_error,
            tls_server_fingerprint=self._tls_server_fingerprint,
        )


def create_http_client(
    instance: dict | None,
    init_config: dict,
    remapper: dict | None = None,
    logger: logging.Logger | logging.LoggerAdapter | None = None,
    *,
    agnostic: bool = False,
    backend: object = 'requests',
    aia_chasing_max_depth: int = DEFAULT_AIA_CHASING_MAX_DEPTH,
    tls_server_name: str | None = None,
    tls_verify_proxy: bool = False,
    tls_client_cert_error: type[Exception] | None = None,
    tls_server_fingerprint: str | None = None,
    auth_token_validator: Callable[[Any], None] | None = None,
) -> HTTPClient:
    """Create an HTTP client from integration settings.

    See [Advanced TLS options](https://datadoghq.dev/integrations-core/developer/base/http/#advanced-tls-options).

    Parameters:
        instance: Settings for a single check instance.
        init_config: Check-wide defaults for supported settings.
        remapper: Mapping from integration-specific names to standard HTTP options.
        logger: Logger for HTTP client diagnostics.
        agnostic: Use backend-neutral responses and errors.
        backend: Select the transport for backend-neutral clients.
        aia_chasing_max_depth: Limit how far to follow certificate issuer links after a TLS error.
        tls_server_name: Override the origin TLS name unless Host-header mode is active.
        tls_verify_proxy: Verify HTTPS proxies separately using system trust.
        tls_client_cert_error: Exception type for local client certificate or key loading failures.
        tls_server_fingerprint: Pin the endpoint's leaf certificate with the Requests backend.
        auth_token_validator: Callback that validates the resolved `auth_token` before the first token read.
    """
    wrapper = RequestsWrapper
    if agnostic and backend != 'requests':
        if backend != 'httpx2':
            raise ConfigurationError('http_backend must be either requests or httpx2')
        if tls_server_fingerprint is not None:
            raise ConfigurationError('httpx2 does not support tls_server_fingerprint; use the Requests backend')

        if uses_boringssl_or_pyopenssl() or os.environ.get(EnvVars.HTTPX2_TLS_PROVIDER_RESTRICTED) == '1':
            raise ConfigurationError(
                'http_backend: httpx2 is incompatible with use_boringssl or active urllib3 PyOpenSSL injection; '
                'use the Requests backend'
            )

        try:
            from .httpx2_adapter import HTTPX2Wrapper
        except ModuleNotFoundError as exc:
            raise ConfigurationError(
                'http_backend is set to httpx2, but httpx2 or a dependency is not installed'
            ) from exc

        wrapper = HTTPX2Wrapper

    return wrapper(
        instance or {},
        init_config,
        remapper,
        logger,
        agnostic=agnostic,
        aia_chasing_max_depth=aia_chasing_max_depth,
        tls_server_name=tls_server_name,
        tls_verify_proxy=tls_verify_proxy,
        tls_client_cert_error=tls_client_cert_error,
        tls_server_fingerprint=tls_server_fingerprint,
        auth_token_validator=auth_token_validator,
    )


@contextmanager
def handle_kerberos_keytab(keytab_file):
    # There are no keytab options in any wrapper libs. The env var will be
    # used directly by C lib, see: https://web.mit.edu/kerberos/krb5-1.11
    #
    # `Add support for a "default client keytab". Its location is determined by
    # the KRB5_CLIENT_KTNAME environment variable, the default_client_keytab
    # profile relation, or a hardcoded path (TBD).`
    old_keytab_path = os.environ.get('KRB5_CLIENT_KTNAME')
    os.environ['KRB5_CLIENT_KTNAME'] = keytab_file

    yield

    if old_keytab_path is None:
        del os.environ['KRB5_CLIENT_KTNAME']
    else:
        os.environ['KRB5_CLIENT_KTNAME'] = old_keytab_path


@contextmanager
def handle_kerberos_cache(cache_file_path):
    """
    :param cache_file_path: Location of the Kerberos credentials (ticket) cache. It defaults to /tmp/krb5cc_[uid]
    """
    old_cache_path = os.environ.get('KRB5CCNAME')
    os.environ['KRB5CCNAME'] = cache_file_path

    yield

    if old_cache_path is None:
        del os.environ['KRB5CCNAME']
    else:
        os.environ['KRB5CCNAME'] = old_cache_path


def should_bypass_proxy(url, no_proxy_uris):
    # Accepts a URL and a list of no_proxy URIs
    # Returns True if URL should bypass the proxy.
    parsed_uri_parts = urlparse(url)
    parsed_uri = parsed_uri_parts.hostname

    if '*' in no_proxy_uris:
        # A single * character is supported, which matches all hosts, and effectively disables the proxy.
        # See: https://curl.haxx.se/libcurl/c/CURLOPT_NOPROXY.html
        return True

    if parsed_uri_parts.scheme == "unix":
        # Unix domain sockets semantically do not make sense to proxy
        return True

    for no_proxy_uri in no_proxy_uris:
        try:
            # If no_proxy_uri is an IP or IP CIDR.
            # A ValueError is raised if address does not represent a valid IPv4 or IPv6 address.
            ip_network = ipaddress.ip_network(ensure_unicode(no_proxy_uri))
            ip_address = ipaddress.ip_address(ensure_unicode(parsed_uri))
            if ip_address in ip_network:
                return True
        except ValueError:
            # Treat no_proxy_uri as a domain name
            # A domain name matches that name and all subdomains.
            #   e.g. "foo.com" matches "foo.com" and "bar.foo.com"
            # A domain name with a leading "." matches subdomains only.
            #   e.g. ".y.com" matches "x.y.com" but not "y.com".
            if no_proxy_uri.startswith((".", "*.")):
                # Support wildcard subdomain; treat as leading dot "."
                # e.g. "*.example.domain" as ".example.domain"
                dot_no_proxy_uri = no_proxy_uri.lstrip("*")
            else:
                # Used for matching subdomains.
                dot_no_proxy_uri = ".{}".format(no_proxy_uri)
            if no_proxy_uri == parsed_uri or parsed_uri.endswith(dot_no_proxy_uri):
                return True
    return False


def create_basic_auth(config):
    # Since this is the default case, only activate when all fields are explicitly set
    if config['username'] is not None and config['password'] is not None:
        if config['use_legacy_auth_encoding']:
            return config['username'], config['password']
        else:
            return ensure_bytes(config['username']), ensure_bytes(config['password'])


def create_digest_auth(config):
    return requests_auth.HTTPDigestAuth(config['username'], config['password'])


def create_ntlm_auth(config):
    return requests_ntlm.HttpNtlmAuth(config['ntlm_domain'], config['password'])


def create_kerberos_auth(config):
    KERBEROS_STRATEGIES['required'] = requests_kerberos.REQUIRED
    KERBEROS_STRATEGIES['optional'] = requests_kerberos.OPTIONAL
    KERBEROS_STRATEGIES['disabled'] = requests_kerberos.DISABLED

    # For convenience
    if config['kerberos_auth'] is None or is_affirmative(config['kerberos_auth']):
        config['kerberos_auth'] = 'required'

    if config['kerberos_auth'] not in KERBEROS_STRATEGIES:
        raise ConfigurationError(
            'Invalid Kerberos strategy `{}`, must be one of: {}'.format(
                config['kerberos_auth'], ' | '.join(KERBEROS_STRATEGIES)
            )
        )

    return requests_kerberos.HTTPKerberosAuth(
        mutual_authentication=KERBEROS_STRATEGIES[config['kerberos_auth']],
        delegate=is_affirmative(config['kerberos_delegate']),
        force_preemptive=is_affirmative(config['kerberos_force_initiate']),
        hostname_override=config['kerberos_hostname'],
        principal=config['kerberos_principal'],
    )


def create_aws_auth(config):
    for setting in ('aws_host', 'aws_region', 'aws_service'):
        if not config[setting]:
            raise ConfigurationError('AWS auth requires the setting `{}`'.format(setting))

    return _http_utils.BotoAWSRequestsAuth(
        aws_host=config['aws_host'], aws_region=config['aws_region'], aws_service=config['aws_service']
    )


AUTH_TYPES = {
    'basic': create_basic_auth,
    'digest': create_digest_auth,
    'ntlm': create_ntlm_auth,
    'kerberos': create_kerberos_auth,
    'aws': create_aws_auth,
}


def create_auth_token_handler(config):
    if not isinstance(config, dict):
        raise ConfigurationError('The `auth_token` field must be a mapping')
    elif 'reader' not in config or 'writer' not in config:
        raise ConfigurationError('The `auth_token` field must define both `reader` and `writer` settings')

    config = deepcopy(config)

    reader_config = config['reader']
    if not isinstance(reader_config, dict):
        raise ConfigurationError('The `reader` settings of field `auth_token` must be a mapping')

    writer_config = config['writer']
    if not isinstance(writer_config, dict):
        raise ConfigurationError('The `writer` settings of field `auth_token` must be a mapping')

    reader_type = reader_config.pop('type', '')
    if not isinstance(reader_type, str):
        raise ConfigurationError('The reader `type` of field `auth_token` must be a string')
    elif not reader_type:
        raise ConfigurationError('The reader `type` of field `auth_token` is required')
    elif reader_type not in AUTH_TOKEN_READERS:
        raise ConfigurationError(
            'Unknown `auth_token` reader type, must be one of: {}'.format(', '.join(sorted(AUTH_TOKEN_READERS)))
        )

    writer_type = writer_config.pop('type', '')
    if not isinstance(writer_type, str):
        raise ConfigurationError('The writer `type` of field `auth_token` must be a string')
    elif not writer_type:
        raise ConfigurationError('The writer `type` of field `auth_token` is required')
    elif writer_type not in AUTH_TOKEN_WRITERS:
        raise ConfigurationError(
            'Unknown `auth_token` writer type, must be one of: {}'.format(', '.join(sorted(AUTH_TOKEN_WRITERS)))
        )

    reader = AUTH_TOKEN_READERS[reader_type](reader_config)
    writer = AUTH_TOKEN_WRITERS[writer_type](writer_config)

    return AuthTokenHandler(reader, writer)


class AuthTokenHandler(object):
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer

    def poll(self, **request):
        """Read a token and apply it to the check's request options.

        If `configure_token_session` is supplied, a reader that opens its own session must call it with that
        session before sending. The hook selects the transport without replacing the reader's own request policy.
        """
        token = self.reader.read(**request)
        if token is not None:
            self.writer.write(token, **request)


class AuthTokenFileReader(object):
    def __init__(self, config):
        self._path = config.get('path', '')
        if not isinstance(self._path, str):
            raise ConfigurationError('The `path` setting of `auth_token` reader must be a string')
        elif not self._path:
            raise ConfigurationError('The `path` setting of `auth_token` reader is required')

        self._pattern = config.get('pattern')
        if self._pattern is not None:
            if not isinstance(self._pattern, str):
                raise ConfigurationError('The `pattern` setting of `auth_token` reader must be a string')
            else:
                self._pattern = re.compile(self._pattern)
                if self._pattern.groups != 1:
                    raise ValueError(
                        'The pattern `{}` setting of `auth_token` reader must define exactly one group'.format(
                            self._pattern.pattern
                        )
                    )

        # Cache all updates just in case
        self._token = None

    def read(self, **request):
        if self._token is None or 'error' in request:
            with open(self._path, 'r', encoding='utf-8') as f:
                content = f.read()

            if self._pattern is None:
                self._token = content.strip()
            else:
                match = self._pattern.search(content)
                if not match:
                    raise ValueError(
                        'The pattern `{}` does not match anything in file: {}'.format(self._pattern.pattern, self._path)
                    )

                self._token = match.group(1)

            return self._token


class AuthTokenOAuthReader(object):
    def __init__(self, config):
        self._url = config.get('url', '')
        if not isinstance(self._url, str):
            raise ConfigurationError('The `url` setting of `auth_token` reader must be a string')
        elif not self._url:
            raise ConfigurationError('The `url` setting of `auth_token` reader is required')

        self._client_id = config.get('client_id', '')
        if not isinstance(self._client_id, str):
            raise ConfigurationError('The `client_id` setting of `auth_token` reader must be a string')
        elif not self._client_id:
            raise ConfigurationError('The `client_id` setting of `auth_token` reader is required')

        self._client_secret = config.get('client_secret', '')
        if not isinstance(self._client_secret, str):
            raise ConfigurationError('The `client_secret` setting of `auth_token` reader must be a string')
        elif not self._client_secret:
            raise ConfigurationError('The `client_secret` setting of `auth_token` reader is required')

        self._basic_auth = config.get('basic_auth', False)
        if not isinstance(self._basic_auth, bool):
            raise ConfigurationError('The `basic_auth` setting of `auth_token` reader must be a boolean')

        self._fetch_options = {'token_url': self._url}
        if self._basic_auth:
            self._fetch_options['auth'] = requests_auth.HTTPBasicAuth(self._client_id, self._client_secret)
        else:
            self._fetch_options['client_id'] = self._client_id
            self._fetch_options['client_secret'] = self._client_secret

        self._options = config.get('options', {})
        if isinstance(self._options, dict):
            for key, value in self._options.items():
                self._fetch_options[key] = value

        self._token = None
        self._expiration = None

    def read(self, **request):
        if self._token is None or get_timestamp() >= self._expiration or 'error' in request:
            client = _http_utils.oauth2.BackendApplicationClient(client_id=self._client_id)
            oauth = requests_oauthlib.OAuth2Session(client=client)
            if configure_session := request.get('configure_token_session'):
                with closing(oauth):
                    configure_session(oauth)
                    response = oauth.fetch_token(**self._fetch_options)
            else:
                response = oauth.fetch_token(**self._fetch_options)

            # https://www.rfc-editor.org/rfc/rfc6749#section-5.2
            if 'error' in response:
                raise Exception('OAuth2 client credentials grant error: {}'.format(response['error']))

            # https://www.rfc-editor.org/rfc/rfc6749#section-4.4.3
            self._token = response['access_token']
            self._expiration = get_timestamp()
            try:
                # According to https://www.rfc-editor.org/rfc/rfc6749#section-5.1, the `expires_in` field is optional
                self._expiration += _parse_expires_in(response.get('expires_in'))
            except TypeError:
                LOGGER.debug(
                    'The `expires_in` field of the OAuth2 response is not a number, defaulting to %s',
                    DEFAULT_EXPIRATION,
                )
                self._expiration += DEFAULT_EXPIRATION
            return self._token


class DCOSAuthTokenReader(object):
    def __init__(self, config):
        self._login_url = config.get('login_url', '')
        if not isinstance(self._login_url, str):
            raise ConfigurationError('The `login_url` setting of DC/OS auth token reader must be a string')
        elif not self._login_url:
            raise ConfigurationError('The `login_url` setting of DC/OS auth token reader is required')

        self._service_account = config.get('service_account', '')
        if not isinstance(self._service_account, str):
            raise ConfigurationError('The `service_account` setting of DC/OS auth token reader must be a string')
        elif not self._service_account:
            raise ConfigurationError('The `service_account` setting of DC/OS auth token reader is required')

        self._private_key_path = config.get('private_key_path', '')
        if not isinstance(self._private_key_path, str):
            raise ConfigurationError('The `private_key_path` setting of DC/OS auth token reader must be a string')
        elif not self._private_key_path:
            raise ConfigurationError('The `private_key_path` setting of DC/OS auth token reader is required')

        self._expiration = config.get('expiration', 300)  # default to 5 minutes
        if not isinstance(self._expiration, int):
            raise ConfigurationError('The `expiration` setting of DC/OS auth token reader must be an integer')

        self._token = None

    def read(self, **request):
        if self._token is None or 'error' in request:
            with open(self._private_key_path, 'rb') as f:
                private_key = _http_utils.cryptography_serialization.load_pem_private_key(f.read(), password=None)

                serialized_private = private_key.private_bytes(
                    encoding=_http_utils.cryptography_serialization.Encoding.PEM,
                    format=_http_utils.cryptography_serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=_http_utils.cryptography_serialization.NoEncryption(),
                )

                exp = int(get_timestamp() + self._expiration)

                encoded = jwt.encode({'uid': self._service_account, 'exp': exp}, serialized_private, algorithm='RS256')

                headers = {'Content-type': 'application/json'}
                options = {
                    'url': self._login_url,
                    'json': {'uid': self._service_account, 'token': encoded, 'exp': exp},
                    'headers': headers,
                    'verify': False,
                }
                if configure_session := request.get('configure_token_session'):
                    with requests.Session() as session:
                        configure_session(session)
                        r = session.post(**options)
                else:
                    r = requests.post(**options)
                r.raise_for_status()

                self._token = r.json().get('token')

            return self._token


class AuthTokenHeaderWriter(object):
    DEFAULT_PLACEHOLDER = '<TOKEN>'

    def __init__(self, config):
        self._name = config.get('name', '')
        if not isinstance(self._name, str):
            raise ConfigurationError('The `name` setting of `auth_token` writer must be a string')
        elif not self._name:
            raise ConfigurationError('The `name` setting of `auth_token` writer is required')

        self._value = config.get('value', self.DEFAULT_PLACEHOLDER)
        if not isinstance(self._value, str):
            raise ConfigurationError('The `value` setting of `auth_token` writer must be a string')

        self._placeholder = config.get('placeholder', self.DEFAULT_PLACEHOLDER)
        if not isinstance(self._placeholder, str):
            raise ConfigurationError('The `placeholder` setting of `auth_token` writer must be a string')
        elif not self._placeholder:
            raise ConfigurationError('The `placeholder` setting of `auth_token` writer cannot be an empty string')
        elif self._placeholder not in self._value:
            raise ConfigurationError(
                'The `value` setting of `auth_token` writer does not contain the placeholder string `{}`'.format(
                    self._placeholder
                )
            )

    def write(self, token, **request):
        request['default_options']['headers'][self._name] = self._value.replace(self._placeholder, token, 1)


AUTH_TOKEN_READERS = {
    'file': AuthTokenFileReader,
    'oauth': AuthTokenOAuthReader,
    'dcos_auth': DCOSAuthTokenReader,
}
AUTH_TOKEN_WRITERS = {'header': AuthTokenHeaderWriter}


def is_uds_url(url):
    # type: (str) -> bool
    parsed = urlparse(url)
    return parsed.scheme == UDS_SCHEME


def quote_uds_url(url):
    # type: (str) -> str
    """
    Automatically convert an URL like 'unix:///var/run/docker.sock/info' to 'unix://%2Fvar%2Frun%2Fdocker.sock/info'.

    For user experience purposes, since `requests-unixsocket` only accepts the latter form.
    """
    parsed = urlparse(url)

    # When passing an UDS path URL, `netloc` is empty and `path` contains everything that's after '://'.
    # We want to extract the socket path from the URL path, and percent-encode it, and set it as the `netloc`.
    # For now we assume that UDS paths end in '.sock'. This is by far the most common convention.
    uds_path_head, has_dot_sock, path = parsed.path.partition('.sock')
    if not has_dot_sock:
        return url

    uds_path = '{}.sock'.format(uds_path_head)
    netloc = quote(uds_path, safe='')
    parsed = parsed._replace(netloc=netloc, path=path)

    return urlunparse(parsed)


def _parse_expires_in(token_expiration):
    if isinstance(token_expiration, int) or isinstance(token_expiration, float):
        return token_expiration
    if isinstance(token_expiration, str):
        try:
            token_expiration = int(token_expiration)
        except ValueError:
            LOGGER.debug('Could not convert %s to an integer', token_expiration)
    else:
        LOGGER.debug('Unexpected type for `expires_in`: %s.', type(token_expiration))
        token_expiration = None

    return token_expiration


# For documentation generation
# TODO: use an enum and remove STANDARD_FIELDS when mkdocstrings supports it
class StandardFields(object):
    pass


StandardFields.__doc__ = '\n'.join('- `{}`'.format(field) for field in STANDARD_FIELDS)
