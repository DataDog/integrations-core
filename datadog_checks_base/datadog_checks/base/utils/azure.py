# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import os
import re
import sys
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from time import sleep, time
from urllib.parse import urlsplit

from datadog_checks.base.utils.http import create_http_client
from datadog_checks.base.utils.http_exceptions import HTTPClientError
from datadog_checks.base.utils.http_protocol import HTTPClient, HTTPResponse


class AzureTokenError(Exception):
    """An Azure token request failed. Messages exclude credential and response contents."""


@dataclass(frozen=True)
class AzureAccessToken:
    """An Azure access token and its expiration as Unix epoch seconds."""

    token: str = field(repr=False)
    expires_on: int


def get_azure_access_token(
    scope: str, *, client_id: str | None = None, tenant_id: str | None = None, workload_identity: bool = False
) -> AzureAccessToken:
    """Acquire a fresh Azure access token for a single scope.

    With `workload_identity=True`, use the federated token file and allow explicit client and tenant IDs to override the
    environment. Otherwise, select managed or workload identity based on the Azure hosting environment. Service Fabric,
    Azure Arc, and Cloud Shell reject an explicit `client_id`. Callers supply the scope and own token caching. Endpoint
    and credential-file settings come from the trusted Agent process environment, not integration configuration.

    Only VM IMDS retries HTTP 404, 410, 429, and 5xx, at most five times on the selected endpoint. Its per-request
    connect and read timeouts are 2 and 10 seconds, respectively. Retries start immediately, then wait 1.6, 3.2, 6.4,
    and 12.8 seconds (5, 10, 20, and 40 seconds when the preceding response is 410). Transport failures do not retry.

    Raises `AzureTokenError` on invalid configuration, request failure, or an unusable response. Error messages exclude
    credential and response contents.
    """
    if not scope:
        raise AzureTokenError('An Azure token scope is required')
    env = os.environ
    if workload_identity:
        return _workload_token(scope, client_id, tenant_id)

    # Keep azure-identity 1.25.3 precedence. A partial hosted configuration must not fall through to IMDS.
    endpoint = env.get('IDENTITY_ENDPOINT')
    msi_endpoint = env.get('MSI_ENDPOINT')
    identity_header = env.get('IDENTITY_HEADER')
    msi_secret = env.get('MSI_SECRET')
    headers = {'Metadata': 'true'}
    params = {'resource': scope.removesuffix('/.default')}
    if client_id:
        params['client_id'] = client_id
    arc = cloud_shell = imds = False
    fingerprint = None
    if endpoint:
        if identity_header:
            if thumbprint := env.get('IDENTITY_SERVER_THUMBPRINT'):
                if client_id:
                    raise AzureTokenError('Azure Service Fabric managed identity does not accept a client ID')
                if not endpoint.startswith('https://'):
                    raise AzureTokenError('Azure Service Fabric managed identity requires HTTPS')
                fingerprint = re.sub(r'[:\s]', '', thumbprint)
                if not re.fullmatch(r'[0-9a-fA-F]{40}', fingerprint):
                    raise AzureTokenError('Azure Service Fabric managed identity certificate fingerprint is invalid')
                params['api-version'] = '2019-07-01-preview'
                headers = {'Secret': identity_header}
            else:
                params['api-version'] = '2019-08-01'
                headers['X-IDENTITY-HEADER'] = identity_header
        elif env.get('IMDS_ENDPOINT'):
            if client_id:
                raise AzureTokenError('Azure Arc system-assigned identity does not accept a client ID')
            arc = True
            params['api-version'] = '2020-06-01'
        else:
            raise AzureTokenError('Azure hosted identity configuration is incomplete')
    elif msi_endpoint:
        endpoint = msi_endpoint
        if msi_secret:
            headers = {'secret': msi_secret}
            params['api-version'] = '2017-09-01'
            if client_id:
                params['clientid'] = params.pop('client_id')
        else:
            if client_id:
                raise AzureTokenError('Azure Cloud Shell managed identity does not accept a client ID')
            cloud_shell = True
    elif all(env.get(name) for name in ('AZURE_AUTHORITY_HOST', 'AZURE_TENANT_ID', 'AZURE_FEDERATED_TOKEN_FILE')):
        return _workload_token(scope, client_id, None)
    else:
        authority = env.get('AZURE_POD_IDENTITY_AUTHORITY_HOST', 'http://169.254.169.254').rstrip('/')
        endpoint = f'{authority}/metadata/identity/oauth2/token'
        params['api-version'] = '2018-02-01'
        imds = True

    with closing(_token_client(managed=True, tls_server_fingerprint=fingerprint)) as http:
        try:
            if imds:
                return _imds_token(http, endpoint, params, headers)
            requested_at = int(time())
            if cloud_shell:
                with http.post(endpoint, data=params, headers=headers, allow_redirects=False) as response:
                    return _access_token(response, requested_at)
            with http.get(endpoint, params=params, headers=headers, allow_redirects=False) as response:
                if not arc or response.status_code != 401:
                    return _access_token(response, requested_at, legacy_msi=params['api-version'] == '2017-09-01')
                challenge = response.headers.get('WWW-Authenticate', '')
            headers['Authorization'] = f'Basic {_arc_secret(challenge)}'
            requested_at = int(time())
            with http.get(endpoint, params=params, headers=headers, allow_redirects=False) as response:
                return _access_token(response, requested_at)
        except HTTPClientError:
            raise AzureTokenError('Azure managed identity token request could not connect or complete') from None


def _imds_token(http: HTTPClient, endpoint: str, params: dict[str, str], headers: dict[str, str]) -> AzureAccessToken:
    delays = iter(((0, 0), (1.6, 5), (3.2, 10), (6.4, 20), (12.8, 40)))
    while True:
        requested_at = int(time())
        with http.get(endpoint, params=params, headers=headers, allow_redirects=False, timeout=(2, 10)) as response:
            status = response.status_code
            if not (status in (404, 410, 429) or 500 <= status <= 599) or (waits := next(delays, None)) is None:
                return _access_token(response, requested_at)
        delay = waits[1] if status == 410 else waits[0]
        if delay:
            sleep(delay)


def _workload_token(scope: str, client_id: str | None, tenant_id: str | None) -> AzureAccessToken:
    client_id = client_id or os.environ.get('AZURE_CLIENT_ID')
    tenant_id = tenant_id or os.environ.get('AZURE_TENANT_ID')
    token_file = os.environ.get('AZURE_FEDERATED_TOKEN_FILE')
    if not client_id or not tenant_id or not token_file:
        raise AzureTokenError('Azure workload identity requires a client ID, tenant ID and federated token file')
    if not re.fullmatch(r'[A-Za-z0-9.-]+', tenant_id) or tenant_id in ('.', '..'):
        raise AzureTokenError('Azure workload identity tenant ID is invalid')
    authority = os.environ.get('AZURE_AUTHORITY_HOST', 'https://login.microsoftonline.com').rstrip(' /')
    try:
        parsed = urlsplit(authority if '://' in authority else f'https://{authority}')
        valid_authority = (
            parsed.scheme == 'https'
            and parsed.hostname
            and not (parsed.username or parsed.password)
            and not (parsed.path or parsed.query or parsed.fragment)
        )
    except ValueError:
        valid_authority = False
    if not valid_authority:
        raise AzureTokenError('Azure workload identity authority must be an HTTPS host')
    try:
        assertion = Path(token_file).read_text(encoding='utf-8')
    except (OSError, ValueError):
        raise AzureTokenError('Azure workload identity could not read the federated token file') from None
    if not assertion.strip():
        raise AzureTokenError('Azure workload identity federated token file is empty')
    data = {
        'client_id': client_id,
        'client_assertion': assertion,
        'client_assertion_type': 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',
        'grant_type': 'client_credentials',
        'scope': scope,
    }
    with closing(_token_client(managed=False)) as http:
        try:
            requested_at = int(time())
            with http.post(
                f'https://{parsed.netloc}/{tenant_id}/oauth2/v2.0/token', data=data, allow_redirects=False
            ) as response:
                return _access_token(response, requested_at)
        except HTTPClientError:
            raise AzureTokenError('Azure workload identity token request could not connect or complete') from None


def _token_client(*, managed: bool, tls_server_fingerprint: str | None = None) -> HTTPClient:
    # Don't inherit integration authentication or the Agent proxy. Keep environment proxies for Entra HTTPS only.
    http = create_http_client(
        {'skip_proxy': managed},
        {'use_agent_proxy': False},
        {},
        agnostic=True,
        tls_server_fingerprint=tls_server_fingerprint,
    )
    http.trust_env = not managed
    http.disable_auth()
    return http


def _access_token(response: HTTPResponse, requested_at: int, *, legacy_msi: bool = False) -> AzureAccessToken:
    if response.status_code != 200:
        raise AzureTokenError(f'Azure token endpoint returned HTTP {response.status_code}')
    try:
        payload = response.json()
    except ValueError:
        raise AzureTokenError('Azure token endpoint returned invalid JSON') from None
    if not isinstance(payload, dict) or not isinstance(token := payload.get('access_token'), str) or not token.strip():
        raise AzureTokenError('Azure token endpoint did not return an access token')
    try:
        if 'expires_on' in payload:
            expiration = payload['expires_on']
            try:
                expires_on = int(expiration)
            except ValueError:
                if not legacy_msi or not isinstance(expiration, str):
                    raise
                # The legacy MSI endpoint can return platform-specific UTC timestamps instead of epoch seconds.
                for format_string in ('%m/%d/%Y %H:%M:%S +00:00', '%m/%d/%Y %I:%M:%S %p +00:00'):
                    try:
                        expires_on = int(
                            datetime.strptime(expiration, format_string).replace(tzinfo=timezone.utc).timestamp()
                        )
                        break
                    except ValueError:
                        continue
                else:
                    raise
        else:
            expires_on = requested_at + int(payload['expires_in'])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise AzureTokenError('Azure token endpoint returned an invalid or missing expiration') from None
    return AzureAccessToken(token=token, expires_on=expires_on)


def _arc_token_directory() -> Path:
    if sys.platform == 'linux':
        return Path('/var/opt/azcmagent/tokens')
    if sys.platform == 'win32' and (program_data := os.environ.get('PROGRAMDATA')):
        return Path(program_data) / 'AzureConnectedMachineAgent' / 'Tokens'
    raise AzureTokenError('Azure Arc HIMDS challenge directory is not configured for this platform')


def _arc_secret(challenge: str) -> str:
    scheme, _, filename = challenge.partition('=')
    if scheme.lower() != 'basic realm' or not filename:
        raise AzureTokenError('Azure Arc HIMDS challenge is missing or invalid')
    try:
        path = Path(filename)
        directory = _arc_token_directory()
        if path.parent != directory or path.suffix != '.key' or path.is_symlink() or not path.is_file():
            raise AzureTokenError('Azure Arc HIMDS challenge did not identify a key in the token directory')
        with path.open('rb') as key:
            secret = key.read(4097)
        if not secret or len(secret) > 4096:
            raise AzureTokenError('Azure Arc HIMDS challenge key has an invalid size')
        return secret.decode('utf-8')
    except (OSError, ValueError):
        raise AzureTokenError('Azure Arc HIMDS challenge key could not be read') from None
