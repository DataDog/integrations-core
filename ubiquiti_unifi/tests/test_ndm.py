# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json

from datadog_checks.ubiquiti_unifi import UbiquitiUnifiCheck
from datadog_checks.ubiquiti_unifi.constants import OPER_STATUS_DOWN, OPER_STATUS_UP, STATUS_REACHABLE
from datadog_checks.ubiquiti_unifi.ndm_models import (
    DeviceMetadata,
    batch_payloads,
    resolve_device_serial,
)

from .common import register_full_site_responses


def _decode_ndm_events(aggregator) -> list[dict]:
    raw_events = aggregator.get_event_platform_events('network-devices-metadata')
    return [json.loads(event) if isinstance(event, str) else event for event in raw_events]


def test_ndm_devices_interfaces_and_topology(aggregator, dd_run_check, fake_http_response, instance):
    instance['namespace'] = 'lab-net'
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    payloads = _decode_ndm_events(aggregator)
    assert len(payloads) == 1
    payload = payloads[0]
    assert payload['integration'] == 'ubiquiti_unifi'
    assert payload['namespace'] == 'lab-net'

    devices = {d['id']: d for d in payload['devices']}
    # Device IDs are bare serial numbers (colon-stripped uppercase MAC) with NO namespace prefix
    assert set(devices.keys()) == {'020000000001', '020000000002', '020000000003'}

    gw = devices['020000000001']
    assert gw['serial_number'] == '020000000001'
    assert gw['device_type'] == 'router'
    assert gw['vendor'] == 'ubiquiti'
    assert gw['status'] == STATUS_REACHABLE
    assert gw['namespace'] == 'lab-net'
    assert gw['id_tags'] == ['device_namespace:lab-net', 'device_id:020000000001']

    assert devices['020000000002']['device_type'] == 'switch'
    assert devices['020000000003']['device_type'] == 'access_point'

    # Interfaces carry bare serial device_id and Mbps->bps speed conversion
    interfaces = {(i['device_id'], i['index']): i for i in payload['interfaces']}
    assert len(interfaces) == 5
    sw_port1 = interfaces[('020000000002', 1)]
    assert sw_port1['oper_status'] == OPER_STATUS_DOWN
    assert 'speed' not in sw_port1

    sw_port11 = interfaces[('020000000002', 11)]
    assert sw_port11['oper_status'] == OPER_STATUS_UP
    assert sw_port11['speed'] == 1_000_000_000
    assert sw_port11['is_physical'] is True

    # Uplink topology links: switch -> gateway, AP -> switch
    links = {link['id']: link for link in payload['links']}
    assert set(links.keys()) == {'020000000002:020000000001', '020000000003:020000000002'}
    sw_link = links['020000000002:020000000001']
    assert sw_link['local']['device']['dd_id'] == '020000000002'
    assert sw_link['remote']['device']['dd_id'] == '020000000001'


def test_ndm_explicit_serial_preferred_over_mac():
    assert resolve_device_serial({'serial': 'SN123456', 'macAddress': '02:00:00:00:00:01'}) == 'SN123456'
    assert resolve_device_serial({'macAddress': '02:aa:bb:cc:dd:ee'}) == '02AABBCCDDEE'


def test_ndm_disabled_emits_no_events(aggregator, dd_run_check, fake_http_response, instance):
    instance['send_ndm_metadata'] = False
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    assert _decode_ndm_events(aggregator) == []


def test_ndm_payload_batching_splits_at_100():
    items = [
        DeviceMetadata(
            id=f'SN{i:04d}',
            id_tags=['device_namespace:default', f'device_id:SN{i:04d}'],
            tags=['device_namespace:default', f'device_id:SN{i:04d}'],
            ip_address=f'192.0.2.{i % 250 + 1}',
            status=STATUS_REACHABLE,
            name=f'dev-{i}',
            serial_number=f'SN{i:04d}',
            location='Default',
            version='1.0.0',
            product_name='USW',
            model='USW',
            device_type='switch',
            site_id='site-1',
            site_name='Default',
            namespace='default',
        )
        for i in range(105)
    ]
    batches = list(batch_payloads('default', items, collect_timestamp=1_700_000_000))
    assert len(batches) == 2
    assert len(batches[0].devices) == 100
    assert len(batches[1].devices) == 5
