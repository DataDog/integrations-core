# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
FIXTURES_DIR = HERE / 'fixtures'

SITE_ID = '11111111-1111-4111-8111-111111111111'
GATEWAY_ID = '22222222-2222-4222-8222-222222222201'
SWITCH_ID = '22222222-2222-4222-8222-222222222202'
AP_ID = '22222222-2222-4222-8222-222222222203'

BASE_URL = 'https://192.0.2.1:443/proxy/network/integration/v1'

BASE_INSTANCE: dict[str, Any] = {
    'host': '192.0.2.1',
    'api_key': 'test-unifi-api-key',
    'page_size': 2,
    'max_concurrency': 2,
}


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding='utf-8'))


def register_full_site_responses(fake_http_response: Any, *, base_url: str = BASE_URL) -> None:
    fake_http_response(f'{base_url}/info', json_data=load_fixture('info.json'))
    fake_http_response(f'{base_url}/sites', json_data=load_fixture('sites.json'))
    fake_http_response(f'{base_url}/pending-devices', json_data=load_fixture('pending_devices.json'))

    devices_url = f'{base_url}/sites/{SITE_ID}/devices'
    fake_http_response(
        devices_url,
        json_data=load_fixture('devices_page1.json'),
        match_options={'params': {'offset': 0, 'limit': 2}},
    )
    fake_http_response(
        devices_url,
        json_data=load_fixture('devices_page2.json'),
        match_options={'params': {'offset': 2, 'limit': 2}},
    )

    fake_http_response(
        f'{base_url}/sites/{SITE_ID}/devices/{GATEWAY_ID}',
        json_data=load_fixture('device_details_gateway.json'),
    )
    fake_http_response(
        f'{base_url}/sites/{SITE_ID}/devices/{GATEWAY_ID}/statistics/latest',
        json_data=load_fixture('device_stats_gateway.json'),
    )

    fake_http_response(
        f'{base_url}/sites/{SITE_ID}/devices/{SWITCH_ID}',
        json_data=load_fixture('device_details_switch.json'),
    )
    fake_http_response(
        f'{base_url}/sites/{SITE_ID}/devices/{SWITCH_ID}/statistics/latest',
        json_data=load_fixture('device_stats_switch.json'),
    )

    fake_http_response(
        f'{base_url}/sites/{SITE_ID}/devices/{AP_ID}',
        json_data=load_fixture('device_details_ap.json'),
    )
    fake_http_response(
        f'{base_url}/sites/{SITE_ID}/devices/{AP_ID}/statistics/latest',
        json_data=load_fixture('device_stats_ap.json'),
    )

    fake_http_response(
        f'{base_url}/sites/{SITE_ID}/clients',
        json_data=load_fixture('clients.json'),
    )
    fake_http_response(
        f'{base_url}/sites/{SITE_ID}/vpn/site-to-site-tunnels',
        json_data=load_fixture('vpn_tunnels.json'),
    )
