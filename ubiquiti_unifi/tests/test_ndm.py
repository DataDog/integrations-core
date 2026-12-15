# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json

import pytest

from datadog_checks.ubiquiti_unifi import UbiquitiUnifiCheck
from datadog_checks.ubiquiti_unifi.constants import (
    ADMIN_STATUS_DOWN,
    ADMIN_STATUS_UP,
    OPER_STATUS_DOWN,
    OPER_STATUS_UP,
    STATUS_REACHABLE,
    TOPOLOGY_SOURCE_TYPE_LLDP,
)
from datadog_checks.ubiquiti_unifi.ndm_models import (
    DeviceMetadata,
    batch_payloads,
    resolve_device_serial,
)

from .common import (
    BASE_URL,
    ROOT_URL,
    SITE_ID,
    load_fixture,
    register_empty_site_extras,
    register_full_site_responses,
)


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

    # Rich DeviceMetadata tags
    gw_tags = set(gw['tags'])
    for expected_tag in (
        'device_vendor:ubiquiti',
        'source:ubiquiti_unifi',
        'integration:ubiquiti_unifi',
        'device_mac:02:00:00:00:00:01',
        'device_serial:020000000001',
        'device_state:online',
        'firmware_version:6.0.19',
        'firmware_updatable:false',
        'supported:true',
        'os_name:UniFi OS',
        'device_feature:switching',
        f'site_id:{SITE_ID}',
        'site_ref:default',
        'unifi_console:192.0.2.1',
        'unifi_network_version:11.1.61',
        'unifi_device_tag:core-infra',
    ):
        assert expected_tag in gw_tags

    assert devices['020000000002']['device_type'] == 'switch'
    assert 'unifi_device_tag:core-infra' in devices['020000000002']['tags']
    assert 'unifi_device_tag:floor-1' in devices['020000000002']['tags']
    assert devices['020000000003']['device_type'] == 'access_point'
    assert 'device_feature:accessPoint' in devices['020000000003']['tags']
    assert 'unifi_device_tag:floor-1' in devices['020000000003']['tags']

    # Interfaces: 2 gateway ports + 3 switch ports + 1 AP Ethernet uplink + 3 AP Wi-Fi radios = 9
    interfaces = {(i['device_id'], i['index']): i for i in payload['interfaces']}
    assert len(interfaces) == 9

    # Gateway custom port name + MAC + admin_status
    gw_sfp2 = interfaces[('020000000001', 11)]
    assert gw_sfp2['name'] == 'SFP+ 2'
    assert gw_sfp2['alias'] == 'SFP+ 2'
    assert gw_sfp2['raw_id'] == '11'
    assert gw_sfp2['raw_id_type'] == 'port_idx'
    assert gw_sfp2['mac_address'] == '02:00:00:00:01:0b'
    assert gw_sfp2['admin_status'] == ADMIN_STATUS_UP
    assert gw_sfp2['oper_status'] == OPER_STATUS_UP
    assert gw_sfp2['id_tags'] == ['interface:Port 11']

    # Switch disabled port vs renamed active PoE port
    sw_port1 = interfaces[('020000000002', 1)]
    assert sw_port1['admin_status'] == ADMIN_STATUS_DOWN
    assert sw_port1['oper_status'] == OPER_STATUS_DOWN
    assert 'speed' not in sw_port1

    sw_port11 = interfaces[('020000000002', 11)]
    assert sw_port11['name'] == 'Office AP Uplink'
    assert sw_port11['alias'] == 'Office AP Uplink'
    assert sw_port11['id_tags'] == ['interface:Port 11']
    assert sw_port11['admin_status'] == ADMIN_STATUS_UP
    assert sw_port11['oper_status'] == OPER_STATUS_UP
    assert sw_port11['speed'] == 1_000_000_000
    assert sw_port11['is_physical'] is True

    # AP physical Ethernet uplink port + 3 wireless radios
    ap_eth = interfaces[('020000000003', 1)]
    assert ap_eth['name'] == 'eth0'
    assert ap_eth['alias'] == 'eth0'
    assert ap_eth['raw_id'] == '1'
    assert ap_eth['raw_id_type'] == 'port_idx'
    assert ap_eth['id_tags'] == ['interface:Port 1']
    assert ap_eth['mac_address'] == '02:00:00:00:00:03'
    assert ap_eth['admin_status'] == ADMIN_STATUS_UP
    assert ap_eth['oper_status'] == OPER_STATUS_UP
    assert ap_eth['speed'] == 1_000_000_000
    assert ap_eth['is_physical'] is True

    ap_radio_24 = interfaces[('020000000003', 101)]
    assert ap_radio_24['raw_id'] == 'wifi0'
    assert ap_radio_24['raw_id_type'] == 'radio'
    assert ap_radio_24['id_tags'] == ['radio_band:2.4ghz']
    assert ap_radio_24['mac_address'] == '02:00:00:00:03:24'
    assert ap_radio_24['description'] == '802.11be ch 11 20MHz'
    assert ap_radio_24['oper_status'] == OPER_STATUS_UP

    ap_radio_5 = interfaces[('020000000003', 102)]
    assert ap_radio_5['id_tags'] == ['radio_band:5ghz']

    ap_radio_6 = interfaces[('020000000003', 103)]
    assert ap_radio_6['id_tags'] == ['radio_band:6ghz']
    assert ap_radio_6['description'] == '802.11be ch 37 160MHz'

    # Port-to-port LLDP topology links: switch:17 -> gateway:11, AP:1 -> switch:11
    links = {link['id']: link for link in payload['links']}
    assert set(links.keys()) == {
        '020000000002:17:020000000001:11',
        '020000000003:1:020000000002:11',
    }

    sw_link = links['020000000002:17:020000000001:11']
    assert sw_link['source_type'] == TOPOLOGY_SOURCE_TYPE_LLDP
    assert sw_link['local']['device']['dd_id'] == '020000000002'
    assert sw_link['local']['interface'] == {
        'dd_id': '020000000002:17',
        'id': '17',
        'id_type': 'interface_index',
        'description': 'Gateway Uplink',
    }
    assert sw_link['remote']['device']['dd_id'] == '020000000001'
    assert sw_link['remote']['interface'] == {
        'dd_id': '020000000001:11',
        'id': '11',
        'id_type': 'interface_index',
        'description': 'SFP+ 2',
    }

    ap_link = links['020000000003:1:020000000002:11']
    assert ap_link['source_type'] == TOPOLOGY_SOURCE_TYPE_LLDP
    assert ap_link['local']['interface']['dd_id'] == '020000000003:1'
    assert ap_link['remote']['interface']['dd_id'] == '020000000002:11'


def test_ndm_skips_topology_links_when_ports_unknown(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response, include_stat=False)
    stat_devices = load_fixture('stat_device.json')
    # Remove remote port on switch uplink and local port on AP uplink
    stat_devices['data'][1]['uplink'].pop('uplink_remote_port', None)
    stat_devices['data'][2]['uplink'].pop('port_idx', None)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data=stat_devices)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/health', json_data=load_fixture('stat_health.json'))
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': []})

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    payloads = _decode_ndm_events(aggregator)
    assert len(payloads) == 1
    assert payloads[0]['links'] == []


@pytest.mark.parametrize(
    ('device', 'expected'),
    [
        ({'serial': 'SN123456', 'macAddress': '02:00:00:00:00:01'}, 'SN123456'),
        ({'macAddress': '02:aa:bb:cc:dd:ee'}, '02AABBCCDDEE'),
        ({'macAddress': '02-aa-bb-cc-dd-ff'}, '02AABBCCDDFF'),
        ({'mac': '02:11:22:33:44:55'}, '021122334455'),
        ({'id': '22222222-2222-4222-8222-222222222299'}, None),
    ],
)
def test_ndm_serial_resolution(device, expected):
    assert resolve_device_serial(device) == expected


def test_ndm_skips_device_without_serial_or_mac(aggregator, dd_run_check, fake_http_response, instance):
    no_id_uuid = '22222222-2222-4222-8222-222222222299'
    fake_http_response(f'{BASE_URL}/info', json_data=load_fixture('info.json'))
    fake_http_response(f'{BASE_URL}/sites', json_data=load_fixture('sites.json'))
    fake_http_response(
        f'{BASE_URL}/pending-devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices',
        json_data={
            'offset': 0,
            'limit': 2,
            'count': 1,
            'totalCount': 1,
            'data': [
                {
                    'id': no_id_uuid,
                    'ipAddress': '192.0.2.99',
                    'name': 'Mystery Device',
                    'model': 'USW-Flex',
                    'state': 'ONLINE',
                    'features': ['switching'],
                },
            ],
        },
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices/{no_id_uuid}',
        json_data={
            'id': no_id_uuid,
            'ipAddress': '192.0.2.99',
            'name': 'Mystery Device',
            'model': 'USW-Flex',
            'state': 'ONLINE',
            'features': {'switching': {}},
            'interfaces': {'ports': [{'idx': 1, 'state': 'UP', 'connector': 'RJ45', 'maxSpeedMbps': 1000}]},
        },
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices/{no_id_uuid}/statistics/latest',
        json_data={'interfaces': {}},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/vpn/site-to-site-tunnels',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    register_empty_site_extras(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    assert _decode_ndm_events(aggregator) == []
    assert any(no_id_uuid in w for w in check.warnings)
    reachability = aggregator.metrics('ubiquiti_unifi.device.reachability')
    assert len(reachability) == 1
    assert not any(tag.startswith('device_id:') for tag in reachability[0].tags)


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
