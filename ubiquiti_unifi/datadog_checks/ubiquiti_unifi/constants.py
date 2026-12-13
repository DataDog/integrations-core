# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

INTEGRATION = 'ubiquiti_unifi'
VENDOR = 'ubiquiti'
OS_NAME = 'UniFi OS'

API_PREFIX = '/integration/v1'
API_KEY_HEADER = 'X-API-Key'

PAYLOAD_METADATA_BATCH_SIZE = 100

STATUS_REACHABLE = 1
STATUS_UNREACHABLE = 2

OPER_STATUS_UP = 1
OPER_STATUS_DOWN = 2
OPER_STATUS_UNKNOWN = 4

PORT_OPER_STATUS_MAP: dict[str, int] = {
    'UP': OPER_STATUS_UP,
    'DOWN': OPER_STATUS_DOWN,
    'UNKNOWN': OPER_STATUS_UNKNOWN,
}

# UniFi gateway hardware prefixes (UDM Pro and similar consoles report only "switching" in features).
GATEWAY_MODEL_PREFIXES = ('UDM', 'UDR', 'UCG', 'UXG', 'USG', 'EFG', 'UX7', 'UX-')
GATEWAY_EXACT_MODELS = frozenset({'UX'})
