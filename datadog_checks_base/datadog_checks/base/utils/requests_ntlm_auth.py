# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from base64 import b64decode, b64encode
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import spnego
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from requests.auth import AuthBase
from requests.cookies import extract_cookies_to_jar
from requests.exceptions import RequestException
from requests.utils import rewind_body
from spnego.channel_bindings import GssChannelBindings
from spnego.exceptions import SpnegoError

from .requests_adapter import RequestsResponseAdapter

if TYPE_CHECKING:
    from urllib.parse import SplitResult

    from requests import PreparedRequest, Response


def _channel_bindings(response: Response) -> GssChannelBindings | None:
    certificate = RequestsResponseAdapter(response).get_peer_cert(binary_form=True)
    if not isinstance(certificate, bytes):
        return None

    cert = x509.load_der_x509_certificate(certificate)
    try:
        algorithm = cert.signature_hash_algorithm
    except UnsupportedAlgorithm:
        return None
    # RFC 5929: use SHA-256 for signatures with MD5, SHA-1, or no single hash algorithm.
    if algorithm is None or algorithm.name in ('md5', 'sha1'):
        algorithm = hashes.SHA256()
    return GssChannelBindings(application_data=b'tls-server-end-point:' + cert.fingerprint(algorithm))


class RequestsNtlmAuth(AuthBase):
    """Perform HTTP NTLM negotiation with pyspnego on the requests transport."""

    def __init__(self, username: str | None, password: str | None) -> None:
        self._username = username
        self._password = password

    def __call__(self, request: PreparedRequest) -> PreparedRequest:
        # NTLM authenticates the connection, not each HTTP request.
        request.headers['Connection'] = 'Keep-Alive'
        request.register_hook('response', partial(self._authenticate, target=urlsplit(request.url)))
        return request

    def _authenticate(self, response: Response, *, target: SplitResult, **kwargs: Any) -> Response:
        if urlsplit(response.url)[:2] != target[:2]:
            # Requests copies response hooks to redirects, even when it strips Authorization.
            return response
        if response.status_code == 401:
            challenge_header, auth_header = 'WWW-Authenticate', 'Authorization'
        elif response.status_code == 407:
            challenge_header, auth_header = 'Proxy-Authenticate', 'Proxy-Authorization'
        else:
            return response

        if auth_header in response.request.headers:
            return response
        offered = _challenges(response, challenge_header)
        scheme = next((name for name in ('NTLM', 'Negotiate') if name.lower() in offered), None)
        if scheme is None:
            return response

        challenge = response
        try:
            client = spnego.client(
                self._username,
                self._password,
                hostname=target.hostname or 'unspecified',
                service='http',
                protocol='ntlm',
                channel_bindings=_channel_bindings(response),
                options=(
                    spnego.NegotiateOptions.use_ntlm
                    if self._username and self._password
                    else spnego.NegotiateOptions.none
                ),
            )
            challenge = _retry(response, auth_header, scheme, client.step(), **kwargs)
            token = _challenges(challenge, challenge_header).get(scheme.lower())
            if challenge.status_code != response.status_code or not token:
                return challenge
            return _retry(challenge, auth_header, scheme, client.step(b64decode(token, validate=True)), **kwargs)
        except (SpnegoError, ValueError) as exc:
            challenge.close()
            raise RequestException('NTLM authentication failed', request=response.request) from exc


def _challenges(response: Response, header: str) -> dict[str, str]:
    challenges = {}
    for value in response.headers.get(header, '').split(','):
        scheme, _, token = value.strip().partition(' ')
        challenges[scheme.lower()] = token.strip()
    return challenges


def _retry(response: Response, header: str, scheme: str, token: bytes | None, **kwargs: Any) -> Response:
    request = response.request.copy()
    # Draining the response returns its keep-alive connection to the requests adapter before the next send.
    with response:
        _ = response.content

    if request._body_position is not None or request.headers.get('Transfer-Encoding') == 'chunked':
        rewind_body(request)

    if 'Set-Cookie' in response.headers:
        extract_cookies_to_jar(request._cookies, response.request, response.raw)
        request.headers.pop('Cookie', None)
        request.prepare_cookies(request._cookies)
    request.headers[header] = f'{scheme} {b64encode(token or b"").decode("ascii")}'
    result = response.connection.send(request, **kwargs)
    result.history = [*response.history, response]
    return result
