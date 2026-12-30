# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Rules that turn the labels of an Istio series into `error_source` and `error_reason`.

The table has no dependency on the check, so other collectors can reuse it. The expected results, captured from
real proxies, are in `tests/fixtures/traffic/error_rule_vectors.json`.
"""

from collections.abc import Mapping

# The failure happened past this proxy: the app for a server's sidecar, anything upstream otherwise.
BEYOND_PROXY = 'beyond_proxy'

# First match wins. `DENY` and `CONNECT` come from ztunnel, all other flags from Envoy.
FLAG_RULES: tuple[tuple[frozenset[str], str, str], ...] = (
    (frozenset({'RL', 'RLSE'}), 'proxy', 'rate_limited'),
    (frozenset({'UAEX', 'DENY'}), 'proxy', 'authz_denied'),
    (frozenset({'UO'}), 'proxy', 'circuit_breaker'),
    (frozenset({'UH'}), 'proxy', 'no_healthy_upstream'),
    (frozenset({'NR', 'NC'}), 'proxy', 'no_route'),
    (frozenset({'FI'}), 'proxy', 'fault_injected'),
    (frozenset({'OM', 'DO', 'UDO'}), 'proxy', 'overload'),
    (frozenset({'UF'}), BEYOND_PROXY, 'connect_failure'),
    (frozenset({'DF'}), BEYOND_PROXY, 'dns_failure'),
    (frozenset({'CONNECT'}), 'upstream', 'connect_failure'),
    (frozenset({'UC', 'UR', 'LR', 'UPE'}), BEYOND_PROXY, 'connection_reset'),
    (frozenset({'UT'}), BEYOND_PROXY, 'timeout'),
    (frozenset({'DC', 'DR'}), 'client', 'disconnected'),
    (frozenset({'DPE', 'IH'}), 'client', 'bad_request'),
    (frozenset({'SI', 'DT'}), 'unknown', 'timeout'),
)

# Retries exhausted and delay injected: they describe a request, but never decide its outcome.
IGNORED_FLAGS = frozenset({'', '-', 'URX', 'DI'})

DETAILS_RULES = {
    'authz_denied': ('proxy', 'authz_denied'),
    'authn_denied': ('proxy', 'authn_denied'),
    'direct_response': ('proxy', 'direct_response'),
    'other': ('proxy', 'other'),
}


def classify_details(value: str | None) -> str | None:
    """Reduce `response_code_details` to a fixed value. Return `None` when the proxy does not expose it.

    Accepts both the raw Envoy value and the value already reduced by an Istio `Telemetry` resource.
    """
    if value in (None, '', 'none', 'unknown'):
        return None
    if value in DETAILS_RULES or value == 'via_upstream':
        return value
    if value.startswith(('rbac_access_denied', 'ext_authz')):
        return 'authz_denied'
    if value.startswith('jwt_authn_access_denied'):
        return 'authn_denied'
    return 'other'


def is_error_code(code: str | None) -> bool:
    """TCP series have no code. A code that is not a number cannot be read as a success."""
    if not code:
        return False
    return not code.isdecimal() or int(code) == 0 or int(code) >= 400


def classify_error(labels: Mapping[str, str]) -> tuple[str, str | None]:
    """Return `(error_source, error_reason)` for the raw labels of an Istio series."""
    from_server_proxy = labels['reporter'] == 'destination'
    code = labels.get('response_code')
    grpc_status = labels.get('grpc_response_status') or '0'
    flags = set(labels.get('response_flags', '-').split(',')) - IGNORED_FLAGS
    details = classify_details(labels.get('response_code_details'))

    # The server's proxy reports a denied gRPC call as HTTP 200 with no gRPC status and no flag, so the details
    # are the only sign of an error.
    denied = details in ('authz_denied', 'authn_denied')
    if not (flags or denied or grpc_status != '0' or is_error_code(code)):
        return 'none', None

    if labels.get('destination_service_name') == 'BlackHoleCluster':
        return 'proxy', 'external_blocked'

    for names, source, reason in FLAG_RULES:
        if flags & names:
            if source == BEYOND_PROXY:
                source = 'app' if from_server_proxy else 'upstream'
            elif 'CONNECT' in names and from_server_proxy:
                # Also seen when the client gave up and the app was fine
                source = 'unknown'
            return source, reason
    if flags:
        return 'unknown', 'other'

    if details in DETAILS_RULES:
        return DETAILS_RULES[details]
    if details is None and (code in ('401', '403') or grpc_status in ('7', '16')):
        return 'unknown', 'possible_auth_denied'
    return 'upstream' if labels['reporter'] == 'source' else 'app', 'error_response'
