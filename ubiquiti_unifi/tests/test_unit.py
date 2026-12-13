# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json

import pytest

from datadog_checks.base.utils.http_exceptions import HTTPClientConnectionError, HTTPClientStatusError
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.ubiquiti_unifi import UbiquitiUnifiCheck

from .common import BASE_URL, SITE_ID, SWITCH_ID, load_fixture, register_full_site_responses


def test_full_check_metrics_and_metadata(
    aggregator, datadog_agent, dd_run_check, fake_http, fake_http_response, instance
):
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=1, tags=['console_host:192.0.2.1'])
    aggregator.assert_metric('ubiquiti_unifi.device.pending_adoption.count', value=1, tags=['console_host:192.0.2.1'])

    # Site summaries
    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=1,
        tags=[
            'console_host:192.0.2.1',
            'site:default',
            'site_name:Default',
            'device_state:online',
            'device_type:router',
        ],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=1,
        tags=[
            'console_host:192.0.2.1',
            'site:default',
            'site_name:Default',
            'device_state:online',
            'device_type:switch',
        ],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=1,
        tags=[
            'console_host:192.0.2.1',
            'site:default',
            'site_name:Default',
            'device_state:online',
            'device_type:access_point',
        ],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.clients',
        value=1,
        tags=['console_host:192.0.2.1', 'site:default', 'site_name:Default', 'client_type:wired'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.clients',
        value=2,
        tags=['console_host:192.0.2.1', 'site:default', 'site_name:Default', 'client_type:wireless'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.vpn.tunnels',
        value=1,
        tags=['console_host:192.0.2.1', 'site:default', 'site_name:Default', 'vpn_type:ipsec'],
    )

    # Device metrics across all 3 paginated devices
    gateway_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
        'device_model:UDM Pro',
        'device_ip:192.0.2.1',
        'firmware_version:6.0.19',
    ]
    aggregator.assert_metric('ubiquiti_unifi.device.reachability', value=1, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.state', value=1, tags=[*gateway_tags, 'device_state:online'])
    aggregator.assert_metric('ubiquiti_unifi.device.firmware.updatable', value=0, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.uptime', value=1200540, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.cpu.usage', value=16.7, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.memory.usage', value=53.3, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.load.1m', value=1.56, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.load.5m', value=1.79, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.load.15m', value=1.72, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.heartbeat.age', count=1, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.uplink.rx.rate', value=396704, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.uplink.tx.rate', value=686360, tags=gateway_tags)

    # PoE switch port UP vs DOWN and firmware updatable
    switch_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        'device_namespace:default',
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'device_model:USW-24-PoE',
        'device_ip:192.0.2.2',
        'firmware_version:7.6.11',
    ]
    aggregator.assert_metric('ubiquiti_unifi.device.firmware.updatable', value=1, tags=switch_tags)
    aggregator.assert_metric(
        'ubiquiti_unifi.interface.oper.status',
        value=0,
        tags=[*switch_tags, 'interface:Port 1', 'port_idx:1', 'connector:rj45', 'port_state:down'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.interface.oper.status',
        value=1,
        tags=[*switch_tags, 'interface:Port 11', 'port_idx:11', 'connector:rj45', 'port_state:up'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.interface.speed',
        value=1000,
        tags=[*switch_tags, 'interface:Port 11', 'port_idx:11', 'connector:rj45'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.interface.speed.max',
        value=1000,
        tags=[*switch_tags, 'interface:Port 11', 'port_idx:11', 'connector:rj45'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.interface.poe.status',
        value=1,
        tags=[
            *switch_tags,
            'interface:Port 11',
            'port_idx:11',
            'connector:rj45',
            'poe_state:up',
            'poe_standard:802.3at',
            'poe_enabled:true',
        ],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.interface.poe.status',
        value=0,
        tags=[
            *switch_tags,
            'interface:Port 1',
            'port_idx:1',
            'connector:rj45',
            'poe_state:down',
            'poe_standard:802.3at',
            'poe_enabled:true',
        ],
    )

    # Tri-band AP radio metrics
    ap_6ghz_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        'device_namespace:default',
        'device_id:020000000003',
        'device_name:Office AP Pro',
        'device_type:access_point',
        'device_model:U7 Pro XG',
        'device_ip:192.0.2.3',
        'firmware_version:8.8.14',
        'radio_band:6ghz',
        'wlan_standard:802.11be',
        'channel_width_mhz:160',
    ]
    aggregator.assert_metric('ubiquiti_unifi.radio.channel', value=37, tags=ap_6ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.tx_retries', value=11.4, tags=ap_6ghz_tags)

    aggregator.assert_metrics_using_metadata(
        get_metadata_metrics(),
        check_submission_type=True,
        check_symmetric_inclusion=True,
    )
    aggregator.assert_all_metrics_covered()
    assert aggregator.service_check_names == []

    datadog_agent.assert_metadata(
        check.check_id,
        {
            'version.scheme': 'semver',
            'version.major': '11',
            'version.minor': '1',
            'version.patch': '61',
            'version.raw': '11.1.61',
        },
    )

    assert fake_http.requests
    assert all(req.options.get('headers', {}).get('X-API-Key') == 'test-unifi-api-key' for req in fake_http.requests)


@pytest.mark.parametrize(
    ('failure_mode', 'expected_exc'),
    [
        ('connection_error', HTTPClientConnectionError),
        ('http_401', HTTPClientStatusError),
        ('invalid_json', json.JSONDecodeError),
    ],
)
def test_can_connect_failure(aggregator, fake_http, fake_http_response, instance, failure_mode, expected_exc):
    if failure_mode == 'connection_error':
        fake_http.register_response('GET', f'{BASE_URL}/info', HTTPClientConnectionError('unreachable'))
    elif failure_mode == 'http_401':
        fake_http_response(f'{BASE_URL}/info', status_code=401, content='Unauthorized')
    else:
        fake_http_response(
            f'{BASE_URL}/info',
            status_code=200,
            content='not-json',
            json_error=json.JSONDecodeError('Expecting value', 'not-json', 0),
        )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    check.run_check_initializations()
    with pytest.raises(expected_exc):
        check.check(instance)

    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=0, tags=['console_host:192.0.2.1'])


def test_pagination_stops_on_zero_count_page(aggregator, dd_run_check, fake_http_response, instance):
    fake_http_response(f'{BASE_URL}/info', json_data=load_fixture('info.json'))
    fake_http_response(
        f'{BASE_URL}/sites',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 10, 'data': []},
    )
    fake_http_response(
        f'{BASE_URL}/pending-devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=1, tags=['console_host:192.0.2.1'])
    aggregator.assert_metric('ubiquiti_unifi.device.pending_adoption.count', value=0, tags=['console_host:192.0.2.1'])


def test_pagination_stops_and_deduplicates_on_repeated_page_without_total_count(
    aggregator, dd_run_check, fake_http, fake_http_response, instance
):
    fake_http_response(f'{BASE_URL}/info', json_data=load_fixture('info.json'))
    fake_http_response(f'{BASE_URL}/sites', json_data=load_fixture('sites.json'))
    fake_http_response(
        f'{BASE_URL}/pending-devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    # Server ignores offset and omits totalCount, repeating the same full page of 2 clients forever
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={
            'offset': 0,
            'limit': 2,
            'count': 2,
            'data': [
                {'id': 'c1', 'type': 'WIRED'},
                {'id': 'c2', 'type': 'WIRED'},
            ],
        },
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/vpn/site-to-site-tunnels',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    # Deduplicated to 2 clients and stopped after the first repeated page (2 total requests)
    aggregator.assert_metric(
        'ubiquiti_unifi.site.clients',
        value=2,
        tags=['console_host:192.0.2.1', 'site:default', 'site_name:Default', 'client_type:wired'],
    )
    client_requests = [r for r in fake_http.requests if r.url.endswith('/clients')]
    assert len(client_requests) == 2


@pytest.mark.parametrize('device_state', ['OFFLINE', 'UPDATING'])
def test_non_online_device_reachability_and_state(aggregator, dd_run_check, fake_http_response, instance, device_state):
    offline_uuid = '22222222-2222-4222-8222-222222222288'
    device_payload = {
        'id': offline_uuid,
        'macAddress': '02:00:00:00:00:88',
        'ipAddress': '192.0.2.88',
        'name': 'Remote AP',
        'model': 'U7 Pro XG',
        'state': device_state,
        'firmwareVersion': '8.8.14',
        'firmwareUpdatable': False,
        'features': ['accessPoint'],
    }
    fake_http_response(f'{BASE_URL}/info', json_data=load_fixture('info.json'))
    fake_http_response(f'{BASE_URL}/sites', json_data=load_fixture('sites.json'))
    fake_http_response(
        f'{BASE_URL}/pending-devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices',
        json_data={'offset': 0, 'limit': 2, 'count': 1, 'totalCount': 1, 'data': [device_payload]},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices/{offline_uuid}',
        json_data={**device_payload, 'features': {'accessPoint': {}}, 'interfaces': {}},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices/{offline_uuid}/statistics/latest',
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

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    expected_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        'device_namespace:default',
        'device_name:Remote AP',
        'device_type:access_point',
        'device_id:020000000088',
        'device_model:U7 Pro XG',
        'device_ip:192.0.2.88',
        'firmware_version:8.8.14',
    ]
    aggregator.assert_metric('ubiquiti_unifi.device.reachability', value=0, tags=expected_tags)
    aggregator.assert_metric(
        'ubiquiti_unifi.device.state',
        value=1,
        tags=[*expected_tags, f'device_state:{device_state.lower()}'],
    )


def test_site_filtering(aggregator, dd_run_check, fake_http_response, instance):
    instance['sites'] = ['branch-office']
    fake_http_response(f'{BASE_URL}/info', json_data=load_fixture('info.json'))
    fake_http_response(
        f'{BASE_URL}/pending-devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(
        f'{BASE_URL}/sites',
        json_data={
            'offset': 0,
            'limit': 2,
            'count': 2,
            'totalCount': 2,
            'data': [
                {'id': SITE_ID, 'internalReference': 'default', 'name': 'Default'},
                {'id': '99999999-9999-4999-8999-999999999999', 'internalReference': 'branch-office', 'name': 'Branch'},
            ],
        },
    )
    fake_http_response(
        f'{BASE_URL}/sites/99999999-9999-4999-8999-999999999999/devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(
        f'{BASE_URL}/sites/99999999-9999-4999-8999-999999999999/clients',
        json_data={'offset': 0, 'limit': 2, 'count': 1, 'totalCount': 1, 'data': [{'type': 'WIRED', 'id': 'c1'}]},
    )
    fake_http_response(
        f'{BASE_URL}/sites/99999999-9999-4999-8999-999999999999/vpn/site-to-site-tunnels',
        status_code=404,
        content='Not Found',
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric(
        'ubiquiti_unifi.site.clients',
        value=1,
        tags=['console_host:192.0.2.1', 'site:branch-office', 'site_name:Branch', 'client_type:wired'],
    )
    assert not any('site:default' in m.tags for m in aggregator.metrics('ubiquiti_unifi.site.clients'))
    assert check.warnings == []


def test_partial_device_error_isolation(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response)
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/devices/{SWITCH_ID}', status_code=500, content='Server Error')
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices/{SWITCH_ID}/statistics/latest',
        status_code=500,
        content='Server Error',
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.device.cpu.usage', count=2)
    aggregator.assert_metric('ubiquiti_unifi.device.reachability', count=3)
    assert len(check.warnings) == 2
    assert any(SWITCH_ID in w for w in check.warnings)


def test_self_hosted_empty_base_path(aggregator, dd_run_check, fake_http_response, instance):
    instance['port'] = 8443
    instance['base_path'] = ''
    self_hosted_base = 'https://192.0.2.1:8443/integration/v1'

    fake_http_response(f'{self_hosted_base}/info', json_data=load_fixture('info.json'))
    fake_http_response(
        f'{self_hosted_base}/sites',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(
        f'{self_hosted_base}/pending-devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=1, tags=['console_host:192.0.2.1'])


@pytest.mark.parametrize(
    ('overrides', 'expected_error'),
    [
        ({'host': '   '}, 'host'),
        ({'host': 'https://192.0.2.1'}, 'host'),
        ({'host': '192.0.2.1/proxy'}, 'host'),
        ({'api_key': '   '}, 'api_key'),
        ({'base_path': 'proxy/network'}, 'base_path'),
        ({'base_path': '/proxy?foo=1'}, 'base_path'),
        ({'namespace': '  '}, 'namespace'),
    ],
)
def test_config_validation_rejects_invalid_values(dd_run_check, instance, overrides, expected_error):
    instance.update(overrides)
    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    with pytest.raises(Exception, match=rf'ConfigurationError[\s\S]*{expected_error}'):
        dd_run_check(check)
