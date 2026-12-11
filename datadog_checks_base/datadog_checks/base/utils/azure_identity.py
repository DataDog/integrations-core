# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from time import time

from datadog_checks.base.utils.http import create_http_client
from datadog_checks.base.utils.http_exceptions import HTTPClientError
from datadog_checks.base.utils.http_protocol import HTTPClient, HTTPResponse

VM_AUTHORITY = 'http://169.254.169.254'
ARC_AUTHORITY = 'http://127.0.0.1:40342'
ARC_AUTHORITIES = (ARC_AUTHORITY, 'http://localhost:40342')
MANAGED_TOKEN_PATH = '/metadata/identity/oauth2/token'
ENTRA_AUTHORITIES = ('login.microsoftonline.com', 'login.microsoftonline.us', 'login.chinacloudapi.cn')
ARC_KEY_LIMIT = 4096
WORKLOAD_ASSERTION_LIMIT = 64 * 1024


class AzureIdentityError(Exception):
    """Azure identity was unavailable or did not return a usable access token."""


@dataclass(frozen=True)
class AzureAccessToken:
    """An Azure access token and its expiration as Unix epoch seconds."""

    token: str = field(repr=False)
    expires_on: int


def get_azure_token(
    scope: str,
    *,
    auth_type: str = 'managed_identity',
    client_id: str | None = None,
    tenant_id: str | None = None,
) -> AzureAccessToken:
    """Acquire one token without caching it. Supported flows are VM, AKS workload identity, and Arc.

    Managed identity uses the configured Azure hosting environment, defaulting to VM IMDS. Arc accepts
    only the system-assigned identity. Explicit workload identity takes `client_id` and `tenant_id`
    from the caller before falling back to the AKS environment. Workload assertions are sent only to
    Microsoft's public, US Government or China Entra authorities, without a proxy or redirects.
    Raises `AzureIdentityError` on failure; a failed exchange never falls back to another credential.
    """
    if not scope or any(char.isspace() for char in scope):
        raise AzureIdentityError('Azure identity requires one non-empty scope')

    arc = False
    if auth_type == 'managed_identity':
        arc = _use_arc(client_id)
        if not arc and 'AZURE_FEDERATED_TOKEN_FILE' in os.environ:
            # ManagedIdentityCredential selects workload identity only with all AKS markers present.
            if not os.environ.get('AZURE_AUTHORITY_HOST') or not os.environ.get('AZURE_TENANT_ID'):
                raise AzureIdentityError('Incomplete Azure workload identity environment')
            auth_type = 'workload_identity'
            tenant_id = os.environ['AZURE_TENANT_ID']
    elif auth_type != 'workload_identity':
        raise AzureIdentityError('Unsupported Azure identity type')

    # Never inherit check/Agent credentials, proxies, netrc, or a custom TLS trust store for these exchanges.
    http = create_http_client({'skip_proxy': True, 'allow_redirects': False}, {}, agnostic=True)
    http.trust_env = False
    try:
        started = int(time())
        if auth_type == 'workload_identity':
            response = _exchange_workload(http, scope, client_id, tenant_id)
        else:
            response = _exchange_managed(http, scope, client_id, arc)
        with response:
            return _parse_token(response, started)
    except HTTPClientError:
        # Transport exceptions can contain request or response details; don't attach them to this error.
        pass
    finally:
        http.close()
    raise AzureIdentityError('Azure identity endpoint request failed')


def _use_arc(client_id: str | None) -> bool:
    if any(
        os.environ.get(name) for name in ('IDENTITY_HEADER', 'IDENTITY_SERVER_THUMBPRINT', 'MSI_ENDPOINT', 'MSI_SECRET')
    ):
        raise AzureIdentityError('Unsupported Azure managed identity environment')
    endpoint = os.environ.get('IDENTITY_ENDPOINT')
    imds = os.environ.get('IMDS_ENDPOINT')
    if endpoint is not None or imds is not None:
        if imds not in ARC_AUTHORITIES or endpoint not in tuple(host + MANAGED_TOKEN_PATH for host in ARC_AUTHORITIES):
            raise AzureIdentityError('Unsupported Azure managed identity endpoint configuration')
        if client_id:
            raise AzureIdentityError('Azure Arc requires a system-assigned managed identity')
        return True
    return False


def _exchange_managed(http: HTTPClient, scope: str, client_id: str | None, arc: bool) -> HTTPResponse:
    resource = scope.removesuffix('/.default')
    if not resource:
        raise AzureIdentityError('Azure managed identity requires a non-empty resource')
    params = {'resource': resource, 'api-version': '2020-06-01' if arc else '2018-02-01'}
    headers = {'Metadata': 'true'}
    if not arc:
        # Never silently replace a legacy pod identity endpoint with the node's IMDS endpoint.
        if os.environ.get('AZURE_POD_IDENTITY_AUTHORITY_HOST', VM_AUTHORITY).rstrip('/') != VM_AUTHORITY:
            raise AzureIdentityError('Unsupported Azure VM identity endpoint override')
        if client_id:
            params['client_id'] = client_id
        return http.get(VM_AUTHORITY + MANAGED_TOKEN_PATH, params=params, headers=headers)

    # Use a literal loopback address even when the Arc environment names localhost.
    url = ARC_AUTHORITY + MANAGED_TOKEN_PATH
    with http.get(url, params=params, headers=headers) as response:
        if response.status_code != 401:
            raise AzureIdentityError(f'Azure Arc expected a challenge, received HTTP {response.status_code}')
        key = _read_arc_key(response.headers.get('WWW-Authenticate', ''))
    return http.get(url, params=params, headers={**headers, 'Authorization': f'Basic {key}'})


def _arc_key_directory() -> Path:
    if sys.platform == 'linux':
        return Path('/var/opt/azcmagent/tokens')
    if sys.platform == 'win32' and (program_data := os.environ.get('PROGRAMDATA')):
        path = Path(program_data)
        if path.is_absolute() and not path.drive.startswith('\\\\'):
            return path / 'AzureConnectedMachineAgent' / 'Tokens'
    raise AzureIdentityError('Azure Arc challenge directory unavailable on this host')


def _read_arc_key(header: str) -> str:
    match = re.fullmatch(r'Basic realm=(?:"([^"\r\n]+)"|([^"\r\n]+))', header, flags=re.IGNORECASE)
    if not match:
        raise AzureIdentityError('Invalid Azure Arc challenge header')
    key_path = Path(match[1] or match[2])
    if key_path.parent != _arc_key_directory() or not re.fullmatch(r'[A-Za-z0-9_.-]+\.key', key_path.name):
        raise AzureIdentityError('Invalid Azure Arc challenge path')

    try:
        # HIMDS owns the token directory. Reject symlinks and non-regular files from a challenge.
        info = key_path.lstat()
        if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= ARC_KEY_LIMIT:
            with key_path.open('rb') as stream:
                key = stream.read(ARC_KEY_LIMIT + 1).decode('ascii')
            if len(key) <= ARC_KEY_LIMIT and re.fullmatch(r'[!-~]+', key):
                return key
    except (OSError, ValueError):
        pass
    raise AzureIdentityError('Could not read a valid Azure Arc challenge key')


def _exchange_workload(http: HTTPClient, scope: str, client_id: str | None, tenant_id: str | None) -> HTTPResponse:
    tenant_id = tenant_id or os.environ.get('AZURE_TENANT_ID')
    client_id = client_id or os.environ.get('AZURE_CLIENT_ID')
    token_path = os.environ.get('AZURE_FEDERATED_TOKEN_FILE')
    if not tenant_id or not client_id or not token_path:
        raise AzureIdentityError('Azure workload identity requires a tenant ID, client ID and federated token file')
    if tenant_id in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9.-]+', tenant_id):
        raise AzureIdentityError('Invalid Azure workload identity tenant ID')
    authority = os.environ.get('AZURE_AUTHORITY_HOST', ENTRA_AUTHORITIES[0])
    authority = authority.lower().removeprefix('https://').rstrip('/')
    if authority not in ENTRA_AUTHORITIES:
        raise AzureIdentityError('Unsupported Azure workload identity authority')

    assertion = ''
    try:
        # Projected Kubernetes tokens are symlinks and are rotated by replacing their target.
        with Path(token_path).open('r', encoding='utf-8') as stream:
            assertion = stream.read(WORKLOAD_ASSERTION_LIMIT + 1)
    except (OSError, ValueError):
        pass
    if len(assertion) > WORKLOAD_ASSERTION_LIMIT or not assertion.strip():
        raise AzureIdentityError('Could not read a valid Azure workload identity assertion')
    return http.post(
        f'https://{authority}/{tenant_id}/oauth2/v2.0/token',
        data={
            'client_id': client_id,
            'scope': scope,
            'grant_type': 'client_credentials',
            'client_assertion_type': 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',
            'client_assertion': assertion,
        },
    )


def _parse_token(response: HTTPResponse, started: int) -> AzureAccessToken:
    if response.status_code != 200:
        raise AzureIdentityError(f'Azure identity endpoint returned HTTP {response.status_code}')
    try:
        payload = response.json()
        if isinstance(payload, dict) and isinstance(token := payload.get('access_token'), str) and token.strip():
            # Arc can include a formatted date in expires_on; the SDK uses expires_in.
            relative = 'expires_in' in payload
            expiry = payload.get('expires_in' if relative else 'expires_on')
            if type(expiry) is int or isinstance(expiry, str) and re.fullmatch(r'[0-9]+', expiry):
                expires_on = started + int(expiry) if relative else int(expiry)
                if expires_on > time():
                    return AzureAccessToken(token, expires_on)
    except ValueError:
        pass
    raise AzureIdentityError('Azure identity endpoint returned an invalid or expired token')
