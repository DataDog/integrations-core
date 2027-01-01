# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

INTEGRATION = 'ubiquiti_unifi'
VENDOR = 'ubiquiti'
OS_NAME = 'UniFi OS'

API_PREFIX = '/integration/v1'
STAT_API_PREFIX = '/api/s'
API_KEY_HEADER = 'X-API-Key'

PAYLOAD_METADATA_BATCH_SIZE = 100
DEVICE_TAGS_REFRESH_INTERVAL = 300
# Seconds before a site whose /stat/* endpoints were rejected is probed again.
STAT_REPROBE_INTERVAL = 3600
# Seconds a client.count bucket may go unseen before its state is dropped.
CLIENT_STATE_TTL = 3600
# Consecutive missed polls a wireless client's roaming baseline survives before expiring.
ROAM_STATE_GRACE_POLLS = 2
# Maximum cached client roaming baselines before oldest inactive entries are evicted.
MAX_ROAM_STATE_ENTRIES = 10_000

STATUS_REACHABLE = 1
STATUS_UNREACHABLE = 2

OPER_STATUS_UP = 1
OPER_STATUS_DOWN = 2
OPER_STATUS_UNKNOWN = 4

ADMIN_STATUS_UP = 1
ADMIN_STATUS_DOWN = 2

TOPOLOGY_SOURCE_TYPE_LLDP = 'lldp'

PORT_OPER_STATUS_MAP: dict[str, int] = {
    'UP': OPER_STATUS_UP,
    'DOWN': OPER_STATUS_DOWN,
    'UNKNOWN': OPER_STATUS_UNKNOWN,
}

# Mapping from UniFi /stat/device radio identifiers to normalized frequency bands.
RADIO_BAND_MAP: dict[str, str] = {
    'ng': '2.4ghz',
    'na': '5ghz',
    '6e': '6ghz',
}

# Deterministic non-colliding interface indices for AP wireless radios (above physical port indices).
RADIO_INTERFACE_INDEX_MAP: dict[str, int] = {
    '2.4ghz': 101,
    '5ghz': 102,
    '6ghz': 103,
}
RADIO_INTERFACE_INDEX_FALLBACK_START = 104

STAT_FALLBACK_STATUS_CODES = frozenset({401, 403, 404})
OPTIONAL_ENDPOINT_STATUS_CODES = frozenset({404, 405, 501})

# UniFi gateway hardware prefixes (UDM Pro and similar consoles report only "switching" in features).
GATEWAY_MODEL_PREFIXES = ('UDM', 'UDR', 'UCG', 'UXG', 'USG', 'EFG', 'UX7', 'UX-')
GATEWAY_EXACT_MODELS = frozenset({'UX'})
