# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pytest

import datadog_checks.ubiquiti_unifi.check as check_module
from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.base.utils.http_exceptions import HTTPClientConnectionError, HTTPClientStatusError
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.ubiquiti_unifi import UbiquitiUnifiCheck
from datadog_checks.ubiquiti_unifi.constants import (
    CLIENT_STATE_TTL,
    DEVICE_TAGS_REFRESH_INTERVAL,
    STAT_REPROBE_INTERVAL,
)

from .common import (
    AP_ID,
    BASE_URL,
    GATEWAY_ID,
    ROOT_URL,
    SITE_ID,
    SWITCH_ID,
    load_fixture,
    register_empty_site_extras,
    register_full_site_responses,
)


def test_full_check_metrics_and_metadata(
    aggregator, datadog_agent, dd_run_check, fake_http, fake_http_response, instance
):
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=1, tags=['console_host:192.0.2.1'])
    aggregator.assert_metric('ubiquiti_unifi.device.pending_adoption.count', value=1, tags=['console_host:192.0.2.1'])

    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=1,
        tags=[*site_tags, 'device_state:online', 'device_type:router'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=1,
        tags=[*site_tags, 'device_state:online', 'device_type:switch'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=1,
        tags=[*site_tags, 'device_state:online', 'device_type:access_point'],
    )
    aggregator.assert_metric('ubiquiti_unifi.site.clients', value=1, tags=[*site_tags, 'client_type:wired'])
    aggregator.assert_metric('ubiquiti_unifi.site.clients', value=2, tags=[*site_tags, 'client_type:wireless'])
    workstation_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'client_id:33333333-3333-4333-8333-333333333301',
        'client_mac:02:00:00:00:01:01',
        'client_name:Workstation-01',
        'client_type:wired',
        'client_access:default',
        'uplink_port:5',
        'network:LAN',
    ]
    laptop_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'device_id:020000000003',
        'device_name:Office AP Pro',
        'device_type:access_point',
        'client_id:33333333-3333-4333-8333-333333333302',
        'client_mac:02:00:00:00:01:02',
        'client_name:Laptop-01',
        'client_type:wireless',
        'client_access:guest',
        'ssid:Guest-WiFi',
        'network:Guest',
        'radio_band:5ghz',
    ]
    phone_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'device_id:020000000003',
        'device_name:Office AP Pro',
        'device_type:access_point',
        'client_id:33333333-3333-4333-8333-333333333303',
        'client_mac:02:00:00:00:01:03',
        'client_name:Phone-01',
        'client_type:wireless',
        'client_access:default',
        'ssid:Corp-WiFi',
        'network:LAN',
        'radio_band:6ghz',
    ]
    aggregator.assert_metric(
        'ubiquiti_unifi.client.count',
        value=1,
        tags=[
            *site_tags,
            f'site_id:{SITE_ID}',
            'device_namespace:default',
            'device_id:020000000002',
            'device_name:Core Switch 24 PoE',
            'device_type:switch',
            'client_type:wired',
            'network:LAN',
        ],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.client.count',
        value=1,
        tags=[
            *site_tags,
            f'site_id:{SITE_ID}',
            'device_namespace:default',
            'device_id:020000000003',
            'device_name:Office AP Pro',
            'device_type:access_point',
            'client_type:wireless',
            'radio_band:5ghz',
            'ssid:Guest-WiFi',
            'network:Guest',
        ],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.client.count',
        value=1,
        tags=[
            *site_tags,
            f'site_id:{SITE_ID}',
            'device_namespace:default',
            'device_id:020000000003',
            'device_name:Office AP Pro',
            'device_type:access_point',
            'client_type:wireless',
            'radio_band:6ghz',
            'ssid:Corp-WiFi',
            'network:LAN',
        ],
    )
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=3)

    aggregator.assert_metric('ubiquiti_unifi.client.connected', value=1, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.connected', value=1, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.connected', count=3)
    aggregator.assert_metric('ubiquiti_unifi.client.connection_duration', count=1, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.connection_duration', count=3)

    # Guard against emitting the volatile, high-cardinality client_ip tag on client.* series
    for metric_name in aggregator.metric_names:
        if metric_name.startswith('ubiquiti_unifi.client.'):
            for m in aggregator.metrics(metric_name):
                assert all(not t.startswith('client_ip:') for t in m.tags)

    # Wired client /stat/sta metrics (client perspective: wired-tx* -> rx/download, wired-rx* -> tx/upload)
    aggregator.assert_metric('ubiquiti_unifi.client.satisfaction', value=100.0, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bytes.rx', value=12000000.0, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bytes.tx', value=5000000.0, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bandwidth.rx.rate', value=25000 * 8.0, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bandwidth.tx.rate', value=12500 * 8.0, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.signal', count=0, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', count=0, tags=workstation_tags)

    # Wireless client /stat/sta metrics (PHY rates unchanged; throughput normalized to client perspective)
    aggregator.assert_metric('ubiquiti_unifi.client.signal', value=-56.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.snr', value=40.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.tx_rate', value=866700000.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.rx_rate', value=780000000.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.satisfaction', value=98.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bytes.rx', value=8800000.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bytes.tx', value=2400000.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bandwidth.rx.rate', value=16000 * 8.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bandwidth.tx.rate', value=4000 * 8.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=0.0, tags=laptop_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.satisfaction', count=0, tags=phone_tags)
    aggregator.assert_metric('ubiquiti_unifi.site.vpn.tunnels', value=1, tags=[*site_tags, 'vpn_type:ipsec'])
    aggregator.assert_metric('ubiquiti_unifi.site.wans', value=2, tags=site_tags)
    aggregator.assert_metric('ubiquiti_unifi.site.networks', value=2, tags=site_tags)
    aggregator.assert_metric('ubiquiti_unifi.site.wifi_broadcasts', value=1, tags=site_tags)

    gateway_tags = [
        *site_tags,
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
        'device_model:UDM Pro',
        'device_ip:192.0.2.1',
        'firmware_version:6.0.19',
        'unifi_device_tag:core-infra',
    ]
    switch_tags = [
        *site_tags,
        'device_namespace:default',
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'device_model:USW-24-PoE',
        'device_ip:192.0.2.2',
        'firmware_version:7.6.11',
        'unifi_device_tag:core-infra',
        'unifi_device_tag:floor-1',
    ]
    ap_tags = [
        *site_tags,
        'device_namespace:default',
        'device_id:020000000003',
        'device_name:Office AP Pro',
        'device_type:access_point',
        'device_model:U7 Pro XG',
        'device_ip:192.0.2.3',
        'firmware_version:8.8.14',
        'unifi_device_tag:floor-1',
    ]

    # Consistent 5 core metrics emitted on every device type (gateway, switch, AP)
    for dev_tags in (gateway_tags, switch_tags, ap_tags):
        for core_metric in (
            'ubiquiti_unifi.device.uptime',
            'ubiquiti_unifi.device.cpu.usage',
            'ubiquiti_unifi.device.memory.usage',
            'ubiquiti_unifi.device.uplink.rx.rate',
            'ubiquiti_unifi.device.uplink.tx.rate',
        ):
            aggregator.assert_metric(core_metric, count=1, tags=dev_tags)

    # Gateway device & hardware metrics
    aggregator.assert_metric('ubiquiti_unifi.device.reachability', value=1, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.state', value=1, tags=[*gateway_tags, 'device_state:online'])
    aggregator.assert_metric('ubiquiti_unifi.device.firmware.updatable', value=0, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.load.1m', value=1.56, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.load.5m', value=1.79, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.load.15m', value=1.72, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.heartbeat.age', count=1, tags=gateway_tags)
    aggregator.assert_metric(
        'ubiquiti_unifi.device.temperature',
        value=38.0,
        tags=[*gateway_tags, 'sensor_name:cpu', 'sensor_type:cpu'],
    )
    aggregator.assert_metric('ubiquiti_unifi.device.fan.level', value=35.0, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.hardware.status', value=1, tags=gateway_tags)

    gw_storage_tags = [*gateway_tags, 'mount_point:/persistent', 'storage_name:Backup', 'storage_type:eMMC']
    aggregator.assert_metric('ubiquiti_unifi.device.storage.size', value=2000000000.0, tags=gw_storage_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.storage.used', value=400000000.0, tags=gw_storage_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.storage.utilization', value=20.0, tags=gw_storage_tags)

    # Switch PoE budget and utilization (total_max_power=95W, Port 11 draws "8.83"W)
    aggregator.assert_metric('ubiquiti_unifi.device.poe.max_power', value=95.0, tags=switch_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.poe.used_power', value=8.83, tags=switch_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.poe.utilization', value=(8.83 / 95.0) * 100.0, tags=switch_tags)

    # Switch general_temperature fallback + PoE port status/power & counters
    aggregator.assert_metric(
        'ubiquiti_unifi.device.temperature',
        value=42.0,
        tags=[*switch_tags, 'sensor_name:general', 'sensor_type:general'],
    )
    sw_p11_tags = [*switch_tags, 'interface:Port 11', 'port_idx:11', 'connector:rj45']
    aggregator.assert_metric('ubiquiti_unifi.interface.admin.status', value=1, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.bandwidth.rx.rate', value=100000.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.bandwidth.tx.rate', value=200000.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.bandwidth.rx.count', value=81684444051.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.bandwidth.tx.count', value=310434040718.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.packets.rx.count', value=135407622.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.packets.tx.count', value=296283260.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.errors.rx', value=0.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.errors.tx', value=0.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.drops.tx', value=0.0, tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.utilization.rx', value=pytest.approx(0.01), tags=sw_p11_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.utilization.tx', value=pytest.approx(0.02), tags=sw_p11_tags)
    aggregator.assert_metric(
        'ubiquiti_unifi.interface.poe.status',
        value=1,
        tags=[*sw_p11_tags, 'poe_state:up', 'poe_standard:802.3at', 'poe_enabled:true'],
    )
    aggregator.assert_metric('ubiquiti_unifi.interface.poe.power', value=8.83, tags=sw_p11_tags)
    sw_p17_tags = [*switch_tags, 'interface:Port 17', 'port_idx:17', 'connector:rj45']
    aggregator.assert_metric('ubiquiti_unifi.interface.poe.power', count=0, tags=sw_p17_tags)

    # AP physical Ethernet uplink port metrics from /stat/device uplink
    ap_eth_tags = [*ap_tags, 'interface:Port 1', 'port_idx:1']
    aggregator.assert_metric(
        'ubiquiti_unifi.interface.oper.status',
        value=1,
        tags=[*ap_eth_tags, 'port_state:up'],
    )
    aggregator.assert_metric('ubiquiti_unifi.interface.admin.status', value=1, tags=ap_eth_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.speed', value=1000.0, tags=ap_eth_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.speed.max', value=10000.0, tags=ap_eth_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.bandwidth.rx.rate', value=19968.0, tags=ap_eth_tags)
    aggregator.assert_metric('ubiquiti_unifi.interface.drops.rx', value=2.0, tags=ap_eth_tags)

    # Tri-band AP radio metrics (including interference calculation and -1 satisfaction guard)
    ap_24ghz_tags = [
        *ap_tags,
        'radio_band:2.4ghz',
        'wlan_standard:802.11be',
        'channel_width_mhz:20',
    ]
    aggregator.assert_metric('ubiquiti_unifi.radio.channel_width', value=20.0, tags=ap_24ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.clients', value=5.0, tags=ap_24ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.guest_clients', value=1.0, tags=ap_24ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.channel_utilization', value=45.0, tags=ap_24ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.channel_utilization.self_rx', value=20.0, tags=ap_24ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.channel_utilization.self_tx', value=13.0, tags=ap_24ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.channel_utilization.interference', value=12.0, tags=ap_24ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.tx_power', value=23.0, tags=ap_24ghz_tags)
    # 2.4ghz fixture has satisfaction == -1 sentinel -> must not emit
    aggregator.assert_metric('ubiquiti_unifi.radio.satisfaction', count=0, tags=ap_24ghz_tags)

    ap_6ghz_tags = [
        *ap_tags,
        'radio_band:6ghz',
        'wlan_standard:802.11be',
        'channel_width_mhz:160',
    ]
    aggregator.assert_metric('ubiquiti_unifi.radio.channel', value=37.0, tags=ap_6ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.tx_retries', value=11.4, tags=ap_6ghz_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.satisfaction', value=98.0, tags=ap_6ghz_tags)

    # WAN, speedtest, VPN remote users, and site subsystems from /stat/health + gateway
    gw_id_tags = [
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
    ]
    wan1_tags = [*site_tags, *gw_id_tags, 'wan_interface:wan1', 'interface:eth8', 'isp_name:Example ISP']
    aggregator.assert_metric('ubiquiti_unifi.wan.status', value=1, tags=wan1_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.latency', value=6.0, tags=wan1_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.availability', value=100.0, tags=wan1_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.bandwidth.rx.rate', value=49588 * 8.0, tags=wan1_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.bandwidth.tx.rate', value=85795 * 8.0, tags=wan1_tags)
    wan2_tags = [*site_tags, *gw_id_tags, 'wan_interface:wan2', 'interface:eth9']
    # Per-target WAN monitors: deduplicated across monitors + alerting_monitors; down WAN2 omits latency
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.availability',
        value=100.0,
        count=1,
        tags=[*wan1_tags, 'monitor_target:ping.ui.com', 'monitor_type:icmp'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.latency',
        value=5.2,
        count=1,
        tags=[*wan1_tags, 'monitor_target:ping.ui.com', 'monitor_type:icmp'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.availability',
        value=100.0,
        tags=[*wan1_tags, 'monitor_target:1.1.1.1', 'monitor_type:icmp'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.latency',
        value=4.1,
        tags=[*wan1_tags, 'monitor_target:1.1.1.1', 'monitor_type:icmp'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.availability',
        value=99.5,
        tags=[*wan1_tags, 'monitor_target:1.1.1.1', 'monitor_type:dns'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.latency',
        value=8.3,
        tags=[*wan1_tags, 'monitor_target:1.1.1.1', 'monitor_type:dns'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.availability',
        value=99.8,
        tags=[*wan1_tags, 'monitor_target:8.8.8.8', 'monitor_type:icmp'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.latency',
        value=6.4,
        tags=[*wan1_tags, 'monitor_target:8.8.8.8', 'monitor_type:icmp'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.availability',
        value=0.0,
        tags=[*wan2_tags, 'monitor_target:ping.ui.com', 'monitor_type:icmp'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.wan.monitor.latency',
        count=0,
        tags=[*wan2_tags, 'monitor_target:ping.ui.com', 'monitor_type:icmp'],
    )

    speedtest_tags = [
        *site_tags,
        *gw_id_tags,
        'isp_name:Example ISP',
        'speedtest_server_provider:Example Networks',
        'speedtest_server_city:New York',
        'speedtest_server_country:US',
    ]
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.status', value=1, tags=speedtest_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.download', value=942.5, tags=speedtest_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.upload', value=881.2, tags=speedtest_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.latency', value=6.0, tags=speedtest_tags)

    aggregator.assert_metric('ubiquiti_unifi.vpn.remote_users.active', value=2.0, tags=site_tags)
    aggregator.assert_metric('ubiquiti_unifi.vpn.remote_users.rx.bytes', value=1048576.0, tags=site_tags)
    aggregator.assert_metric('ubiquiti_unifi.vpn.remote_users.tx.bytes', value=524288.0, tags=site_tags)
    aggregator.assert_metric(
        'ubiquiti_unifi.site.subsystem.status',
        value=1,
        tags=[*site_tags, 'subsystem:wlan', 'subsystem_status:ok'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.subsystem.bandwidth.rx.rate',
        value=18500 * 8.0,
        tags=[*site_tags, 'subsystem:wlan'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.subsystem.bandwidth.tx.rate',
        value=24100 * 8.0,
        tags=[*site_tags, 'subsystem:wlan'],
    )
    aggregator.assert_metric('ubiquiti_unifi.site.subsystem.users', value=12.0, tags=[*site_tags, 'subsystem:wlan'])
    aggregator.assert_metric('ubiquiti_unifi.site.subsystem.guests', value=1.0, tags=[*site_tags, 'subsystem:wlan'])
    aggregator.assert_metric('ubiquiti_unifi.site.subsystem.iot', value=3.0, tags=[*site_tags, 'subsystem:wlan'])

    # Strict 1:1 parity with metadata.csv and zero service checks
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
    assert all(req.options.get('allow_redirects') is False for req in fake_http.requests)


def test_core_device_metrics_fallback_to_stat_device(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response)
    # Gateway Official stats omit uplink rates and CPU/memory/uptime; /stat/device supplies all 5
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices/{GATEWAY_ID}/statistics/latest',
        json_data={'interfaces': {}},
    )
    # Switch Official stats fail with 500; /stat/device whitespace-padded strings supply core metrics
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices/{SWITCH_ID}/statistics/latest',
        status_code=500,
        content='Server Error',
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    gateway_tags = [
        *site_tags,
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
        'device_model:UDM Pro',
        'device_ip:192.0.2.1',
        'firmware_version:6.0.19',
    ]
    gateway_tags.append('unifi_device_tag:core-infra')
    switch_tags = [
        *site_tags,
        'device_namespace:default',
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'device_model:USW-24-PoE',
        'device_ip:192.0.2.2',
        'firmware_version:7.6.11',
        'unifi_device_tag:core-infra',
        'unifi_device_tag:floor-1',
    ]

    aggregator.assert_metric('ubiquiti_unifi.device.uptime', value=1200540.0, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.cpu.usage', value=16.7, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.memory.usage', value=53.3, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.uplink.rx.rate', value=396704.0, tags=gateway_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.uplink.tx.rate', value=686360.0, tags=gateway_tags)

    aggregator.assert_metric('ubiquiti_unifi.device.uptime', value=1623206.0, tags=switch_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.cpu.usage', value=17.3, tags=switch_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.memory.usage', value=41.3, tags=switch_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.uplink.rx.rate', value=119335 * 8.0, tags=switch_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.uplink.tx.rate', value=44132 * 8.0, tags=switch_tags)


def test_collect_stat_metrics_disabled_skips_stat_endpoints(
    aggregator, dd_run_check, fake_http, fake_http_response, instance
):
    instance['collect_stat_metrics'] = False
    register_full_site_responses(fake_http_response, include_stat=False)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    assert not any('/api/s/' in req.url for req in fake_http.requests)
    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=1)
    aggregator.assert_metric('ubiquiti_unifi.device.cpu.usage', count=3)
    aggregator.assert_metric('ubiquiti_unifi.wan.status', count=0)
    assert check.warnings == []


@pytest.mark.parametrize('status_code', [401, 403, 404])
def test_stat_api_fallback_and_reprobe_on_version_change(
    aggregator, dd_run_check, fake_http, fake_http_response, instance, status_code
):
    register_full_site_responses(fake_http_response, include_stat=False)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', status_code=status_code, content='Denied')
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/health', status_code=status_code, content='Denied')

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])

    # Run 1: /stat/device rejected -> warns once, falls back cleanly to Official API
    dd_run_check(check)
    assert len(check.warnings) == 1
    assert str(status_code) in check.warnings[0]
    aggregator.assert_metric('ubiquiti_unifi.device.cpu.usage', count=3)
    aggregator.assert_metric('ubiquiti_unifi.wan.status', count=0)
    stat_calls_after_run1 = sum(1 for req in fake_http.requests if '/api/s/' in req.url)
    assert stat_calls_after_run1 == 1

    # Run 2: same applicationVersion -> /stat/* is NOT re-probed
    aggregator.reset()
    check.warnings.clear()
    dd_run_check(check)
    assert sum(1 for req in fake_http.requests if '/api/s/' in req.url) == stat_calls_after_run1
    assert check.warnings == []

    # Run 3: applicationVersion changes -> /stat/* is re-probed and succeeds
    fake_http_response(f'{BASE_URL}/info', json_data={'applicationVersion': '11.2.0'})
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data=load_fixture('stat_device.json'))
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/health', json_data=load_fixture('stat_health.json'))
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data=load_fixture('stat_sta.json'))
    aggregator.reset()
    dd_run_check(check)
    assert sum(1 for req in fake_http.requests if '/api/s/' in req.url) > stat_calls_after_run1
    aggregator.assert_metric('ubiquiti_unifi.wan.status', count=2)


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
    register_empty_site_extras(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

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
    register_empty_site_extras(fake_http_response)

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
    branch_id = '99999999-9999-4999-8999-999999999999'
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
                {'id': branch_id, 'internalReference': 'branch-office', 'name': 'Branch'},
            ],
        },
    )
    fake_http_response(
        f'{BASE_URL}/sites/{branch_id}/devices',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{branch_id}/clients',
        json_data={'offset': 0, 'limit': 2, 'count': 1, 'totalCount': 1, 'data': [{'type': 'WIRED', 'id': 'c1'}]},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{branch_id}/vpn/site-to-site-tunnels',
        status_code=404,
        content='Not Found',
    )
    register_empty_site_extras(fake_http_response, site_id=branch_id, site_ref='branch-office')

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

    # All 3 devices still get CPU via /stat/device fallback for the failed switch
    aggregator.assert_metric('ubiquiti_unifi.device.cpu.usage', count=3)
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


@pytest.mark.parametrize('mode', ['empty', 'http_403', 'http_404', 'http_500'])
def test_device_tags_empty_and_error_fallback(aggregator, dd_run_check, fake_http, fake_http_response, instance, mode):
    register_full_site_responses(fake_http_response)
    tags_url = f'{BASE_URL}/sites/{SITE_ID}/device-tags'
    if mode == 'empty':
        fake_http_response(tags_url, json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []})
    elif mode == 'http_403':
        fake_http_response(tags_url, status_code=403, content='Forbidden')
    elif mode == 'http_404':
        fake_http_response(tags_url, status_code=404, content='Not Found')
    else:
        fake_http_response(tags_url, status_code=500, content='Server Error')

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=1, tags=['console_host:192.0.2.1'])
    aggregator.assert_metric('ubiquiti_unifi.device.reachability', count=3)
    for m in aggregator.metrics('ubiquiti_unifi.device.reachability'):
        assert not any(t.startswith('unifi_device_tag:') for t in m.tags)

    raw_events = aggregator.get_event_platform_events('network-devices-metadata')
    assert len(raw_events) == 1
    payload = json.loads(raw_events[0]) if isinstance(raw_events[0], str) else raw_events[0]
    assert len(payload['devices']) == 3
    for dev in payload['devices']:
        assert not any(t.startswith('unifi_device_tag:') for t in dev['tags'])

    if mode == 'http_500':
        assert len(check.warnings) == 1
    else:
        assert check.warnings == []

    if mode in ('http_403', 'http_404'):
        # Negatively cached within refresh interval so subsequent runs do not re-query or warn
        aggregator.reset()
        dd_run_check(check)
        assert sum(1 for req in fake_http.requests if '/device-tags' in req.url) == 1
        assert check.warnings == []


def test_device_tags_cache_across_non_metadata_runs_and_refresh(
    aggregator, dd_run_check, fake_http, fake_http_response, instance, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(check_module.time, 'monotonic', lambda: clock[0])

    register_full_site_responses(fake_http_response)
    tags_url = f'{BASE_URL}/sites/{SITE_ID}/device-tags'
    fake_http_response(
        tags_url,
        json_data={
            'offset': 0,
            'limit': 200,
            'count': 4,
            'totalCount': 4,
            'data': [
                {'id': 't1', 'name': ' floor-1 ', 'deviceIds': [SWITCH_ID]},
                {'id': 't2', 'name': 'core-infra', 'deviceIds': [SWITCH_ID]},
                {'id': 't3', 'name': 'core-infra', 'deviceIds': [SWITCH_ID]},
                {'id': 't4', 'name': '   ', 'deviceIds': [SWITCH_ID]},
            ],
        },
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])

    # Run 1 (t=1000s): fetches /device-tags once, deduplicates/sorts tags, emits on metrics and metadata
    dd_run_check(check)
    assert sum(1 for req in fake_http.requests if '/device-tags' in req.url) == 1
    sw_metrics = [
        m for m in aggregator.metrics('ubiquiti_unifi.device.reachability') if 'device_id:020000000002' in m.tags
    ]
    assert len(sw_metrics) == 1
    assert 'unifi_device_tag:core-infra' in sw_metrics[0].tags
    assert 'unifi_device_tag:floor-1' in sw_metrics[0].tags
    assert sw_metrics[0].tags.count('unifi_device_tag:core-infra') == 1

    # Run 2 (t=1015s, within refresh interval): uses cache without calling /device-tags and keeps tags on metrics
    clock[0] = 1015.0
    aggregator.reset()
    dd_run_check(check)
    assert sum(1 for req in fake_http.requests if '/device-tags' in req.url) == 1
    sw_metrics = [
        m for m in aggregator.metrics('ubiquiti_unifi.device.reachability') if 'device_id:020000000002' in m.tags
    ]
    assert 'unifi_device_tag:core-infra' in sw_metrics[0].tags
    assert 'unifi_device_tag:floor-1' in sw_metrics[0].tags

    # Run 3 (after refresh interval): transient 500 preserves previously cached tags
    clock[0] = 1000.0 + DEVICE_TAGS_REFRESH_INTERVAL + 1.0
    fake_http_response(tags_url, status_code=500, content='Server Error')
    aggregator.reset()
    dd_run_check(check)
    assert sum(1 for req in fake_http.requests if '/device-tags' in req.url) == 2
    assert len(check.warnings) == 1
    sw_metrics = [
        m for m in aggregator.metrics('ubiquiti_unifi.device.reachability') if 'device_id:020000000002' in m.tags
    ]
    assert 'unifi_device_tag:core-infra' in sw_metrics[0].tags
    assert 'unifi_device_tag:floor-1' in sw_metrics[0].tags

    # Run 4: endpoint recovers -> refreshes cache with updated tags
    clock[0] += 15.0
    fake_http_response(
        tags_url,
        json_data={
            'offset': 0,
            'limit': 200,
            'count': 1,
            'totalCount': 1,
            'data': [{'id': 't5', 'name': 'rack-a', 'deviceIds': [SWITCH_ID]}],
        },
    )
    aggregator.reset()
    dd_run_check(check)
    assert sum(1 for req in fake_http.requests if '/device-tags' in req.url) == 3
    sw_metrics = [
        m for m in aggregator.metrics('ubiquiti_unifi.device.reachability') if 'device_id:020000000002' in m.tags
    ]
    assert 'unifi_device_tag:rack-a' in sw_metrics[0].tags
    assert 'unifi_device_tag:core-infra' not in sw_metrics[0].tags

    # Non-metadata check (send_ndm_metadata=False) still attaches device tags to metrics across cached runs
    no_meta_instance = {**instance, 'send_ndm_metadata': False}
    no_meta_check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [no_meta_instance])
    aggregator.reset()
    dd_run_check(no_meta_check)
    assert aggregator.get_event_platform_events('network-devices-metadata') == []
    calls_before = sum(1 for req in fake_http.requests if '/device-tags' in req.url)
    clock[0] += 15.0
    aggregator.reset()
    dd_run_check(no_meta_check)
    assert sum(1 for req in fake_http.requests if '/device-tags' in req.url) == calls_before
    sw_metrics = [
        m for m in aggregator.metrics('ubiquiti_unifi.device.reachability') if 'device_id:020000000002' in m.tags
    ]
    assert 'unifi_device_tag:rack-a' in sw_metrics[0].tags


def test_per_client_metrics_duration_and_optional_tags(
    aggregator, dd_run_check, fake_http_response, instance, monkeypatch
):
    # 2026-01-15T09:05:27Z (exactly 3600s after Workstation-01 connectedAt)
    fixed_now = 1768467927.0
    monkeypatch.setattr(check_module.time, 'time', lambda: fixed_now)

    register_full_site_responses(fake_http_response)
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={
            'offset': 0,
            'limit': 25,
            'count': 3,
            'totalCount': 3,
            'data': [
                {
                    'type': 'WIRED',
                    'id': '33333333-3333-4333-8333-333333333301',
                    'name': 'Alice,  Laptop',
                    'connectedAt': '2026-01-15T08:05:27Z',
                    'ipAddress': '192.0.2.50',
                    'macAddress': '02:00:00:00:01:AA',
                    'uplinkDeviceId': SWITCH_ID,
                    'access': {'type': 'GUEST'},
                },
                {
                    'type': 'VPN',
                    'id': '33333333-3333-4333-8333-333333333309',
                    'name': ', , ',
                    'ipAddress': '192.0.2.99',
                    'uplinkDeviceId': '99999999-9999-4999-8999-999999999999',
                },
                {
                    'type': 'TELEPORT',
                    'id': '33333333-3333-4333-8333-333333333311',
                    'name': 'Remote Phone',
                    'ipAddress': '192.0.2.100',
                },
                {
                    'type': 'WIRED',
                    'id': '33333333-3333-4333-8333-333333333312',
                    'name': 'Unknown-Uplink-Client',
                    'uplinkDeviceId': '99999999-9999-4999-8999-999999999999',
                },
                {
                    'type': 'WIRELESS',
                    'id': '33333333-3333-4333-8333-333333333310',
                    'name': 'Invalid-Time-Client',
                    'connectedAt': 'not-a-timestamp',
                    'uplinkDeviceId': SWITCH_ID,
                },
            ],
        },
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    wired_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'client_id:33333333-3333-4333-8333-333333333301',
        'client_mac:02:00:00:00:01:aa',
        'client_name:Alice Laptop',
        'client_type:wired',
        'client_access:guest',
    ]
    aggregator.assert_metric('ubiquiti_unifi.client.connected', value=1, tags=wired_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.connection_duration', value=3600.0, tags=wired_tags)
    # Guard against emitting the volatile, high-cardinality client_ip tag on client.* series
    for m in aggregator.metrics('ubiquiti_unifi.client.connected'):
        assert all(',' not in t for t in m.tags)
        assert all(not t.startswith('client_ip:') for t in m.tags)

    # VPN client with unmatched uplinkDeviceId falls back to the site's gateway device
    vpn_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
        'client_id:33333333-3333-4333-8333-333333333309',
        'client_type:vpn',
    ]
    aggregator.assert_metric('ubiquiti_unifi.client.connected', value=1, tags=vpn_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.connection_duration', count=0, tags=vpn_tags)
    aggregator.assert_metric(
        'ubiquiti_unifi.client.count',
        value=1,
        tags=[
            *site_tags,
            f'site_id:{SITE_ID}',
            'device_namespace:default',
            'device_id:020000000001',
            'device_name:Lab Gateway Pro',
            'device_type:router',
            'client_type:vpn',
        ],
    )

    # Teleport client without uplinkDeviceId also falls back to the site's gateway device
    teleport_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
        'client_id:33333333-3333-4333-8333-333333333311',
        'client_name:Remote Phone',
        'client_type:teleport',
    ]
    aggregator.assert_metric('ubiquiti_unifi.client.connected', value=1, tags=teleport_tags)
    aggregator.assert_metric(
        'ubiquiti_unifi.client.count',
        value=1,
        tags=[
            *site_tags,
            f'site_id:{SITE_ID}',
            'device_namespace:default',
            'device_id:020000000001',
            'device_name:Lab Gateway Pro',
            'device_type:router',
            'client_type:teleport',
        ],
    )

    # Non-VPN/Teleport client with unmatched uplinkDeviceId omits device_id/device_name/device_type
    unknown_uplink_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'client_id:33333333-3333-4333-8333-333333333312',
        'client_name:Unknown-Uplink-Client',
        'client_type:wired',
    ]
    aggregator.assert_metric('ubiquiti_unifi.client.connected', value=1, tags=unknown_uplink_tags)

    # Client with invalid connectedAt emits client.connected but skips client.connection_duration
    bad_ts_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'client_id:33333333-3333-4333-8333-333333333310',
        'client_name:Invalid-Time-Client',
        'client_type:wireless',
    ]
    aggregator.assert_metric('ubiquiti_unifi.client.connected', value=1, tags=bad_ts_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.connection_duration', count=0, tags=bad_ts_tags)


ENRICHED_CLIENT_COUNT_BUCKETS = [
    [
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'client_type:wired',
        'network:LAN',
    ],
    [
        'device_id:020000000003',
        'device_name:Office AP Pro',
        'device_type:access_point',
        'client_type:wireless',
        'radio_band:5ghz',
        'ssid:Guest-WiFi',
        'network:Guest',
    ],
    [
        'device_id:020000000003',
        'device_name:Office AP Pro',
        'device_type:access_point',
        'client_type:wireless',
        'radio_band:6ghz',
        'ssid:Corp-WiFi',
        'network:LAN',
    ],
]


@pytest.mark.parametrize('explicit', [True, False], ids=['explicit_false', 'default'])
def test_collect_client_metrics_disabled_emits_only_aggregate_counts(
    aggregator, dd_run_check, fake_http, fake_http_response, instance, explicit
):
    if explicit:
        instance['collect_client_metrics'] = False
    else:
        instance.pop('collect_client_metrics')
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    # /stat/sta is still fetched so client.count keeps its SSID, band, and network breakdown.
    assert any('/stat/sta' in req.url for req in fake_http.requests)
    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    aggregator.assert_metric('ubiquiti_unifi.site.clients', value=1, tags=[*site_tags, 'client_type:wired'])
    aggregator.assert_metric('ubiquiti_unifi.site.clients', value=2, tags=[*site_tags, 'client_type:wireless'])
    for bucket_tags in ENRICHED_CLIENT_COUNT_BUCKETS:
        aggregator.assert_metric(
            'ubiquiti_unifi.client.count',
            value=1,
            tags=[*site_tags, f'site_id:{SITE_ID}', 'device_namespace:default', *bucket_tags],
        )
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=3)
    aggregator.assert_metric('ubiquiti_unifi.client.connected', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.connection_duration', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.bytes.rx', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.signal', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', count=0)
    assert check._last_client_roam_counts == {}


@pytest.mark.parametrize('mode', ['stat_sta_404', 'collect_stat_metrics_false'])
def test_client_stat_fallback_preserves_official_client_metrics_and_uplink_tags(
    aggregator, dd_run_check, fake_http, fake_http_response, instance, mode
):
    if mode == 'collect_stat_metrics_false':
        instance['collect_stat_metrics'] = False
        register_full_site_responses(fake_http_response, include_stat=False)
    else:
        register_full_site_responses(fake_http_response)
        fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', status_code=404, content='Not Found')

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    workstation_tags = [
        *site_tags,
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'client_id:33333333-3333-4333-8333-333333333301',
        'client_mac:02:00:00:00:01:01',
        'client_name:Workstation-01',
        'client_type:wired',
        'client_access:default',
    ]
    aggregator.assert_metric('ubiquiti_unifi.client.connected', value=1, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.connection_duration', count=1, tags=workstation_tags)
    aggregator.assert_metric('ubiquiti_unifi.client.bytes.rx', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.signal', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', count=0)

    if mode == 'stat_sta_404':
        # /stat/device and /stat/health keep working while /stat/sta is skipped on subsequent runs
        aggregator.assert_metric('ubiquiti_unifi.wan.status', count=2)
        assert len(check.warnings) == 1
        sta_calls_run1 = sum(1 for req in fake_http.requests if '/stat/sta' in req.url)
        assert sta_calls_run1 == 1

        aggregator.reset()
        check.warnings.clear()
        dd_run_check(check)
        assert sum(1 for req in fake_http.requests if '/stat/sta' in req.url) == sta_calls_run1
        assert check.warnings == []
    else:
        assert not any('/api/s/' in req.url for req in fake_http.requests)
        assert check.warnings == []


def test_speedtest_server_matches_gw_mac_and_country_fallback(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response)

    stat_health = load_fixture('stat_health.json')
    for entry in stat_health['data']:
        if entry.get('subsystem') == 'www':
            entry['gw_mac'] = '02:00:00:00:00:99'
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/health', json_data=stat_health)

    stat_device = load_fixture('stat_device.json')
    stat_device['data'].append(
        {
            'type': 'udm',
            'mac': '02:00:00:00:00:99',
            'speedtest-status': {
                'latency': 11,
                'xput_download': 500.0,
                'xput_upload': 400.0,
                'server': {
                    'provider': 'Acme, Telecom',
                    'city': 'Paris, FR',
                    'country': 'France',
                },
            },
        }
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data=stat_device)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    expected_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        'device_namespace:default',
        'device_id:020000000099',
        'device_type:router',
        'isp_name:Example ISP',
        'speedtest_server_provider:Acme Telecom',
        'speedtest_server_city:Paris FR',
        'speedtest_server_country:France',
    ]
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.status', value=1, tags=expected_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.download', value=942.5, tags=expected_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.upload', value=881.2, tags=expected_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.latency', value=6.0, tags=expected_tags)


def test_wan_health_fallback_attaches_gateway_device_tags(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response)
    # Empty /stat/device forces WAN metrics through the /stat/health fallback path
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data={'meta': {'rc': 'ok'}, 'data': []})

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    gw_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
    ]
    wan_fallback_tags = [*gw_tags, 'wan_interface:wan1', 'isp_name:Example ISP']
    aggregator.assert_metric('ubiquiti_unifi.wan.status', value=1, tags=wan_fallback_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.latency', value=6.0, tags=wan_fallback_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.availability', value=100.0, tags=wan_fallback_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.bandwidth.rx.rate', value=49588 * 8.0, tags=wan_fallback_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.bandwidth.tx.rate', value=85795 * 8.0, tags=wan_fallback_tags)

    st_tags = [*gw_tags, 'isp_name:Example ISP']
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.status', value=1, tags=st_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.download', value=942.5, tags=st_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.upload', value=881.2, tags=st_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.latency', value=6.0, tags=st_tags)


def test_wan_health_fallback_skips_gatewayless_site_with_unknown_wan(
    aggregator, dd_run_check, fake_http_response, instance
):
    register_full_site_responses(fake_http_response)
    # Site with switches/APs only (no gateway device, no WANs)
    devices_page1 = load_fixture('devices_page1.json')
    non_gw_devices = [d for d in devices_page1['data'] if d['id'] != GATEWAY_ID]
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices',
        json_data={
            'offset': 0,
            'limit': 2,
            'count': len(non_gw_devices),
            'totalCount': len(non_gw_devices),
            'data': non_gw_devices,
        },
        match_options={'params': {'offset': 0, 'limit': 2}},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/wans',
        json_data={'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data={'meta': {'rc': 'ok'}, 'data': []})
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/health',
        json_data={
            'meta': {'rc': 'ok'},
            'data': [
                {'subsystem': 'wan', 'status': 'unknown', 'num_gw': 0},
                {'subsystem': 'www', 'status': 'unknown', 'latency': 6},
                {'subsystem': 'lan', 'status': 'ok', 'num_user': 4},
            ],
        },
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.wan.status', count=0)
    aggregator.assert_metric('ubiquiti_unifi.wan.latency', count=0)
    aggregator.assert_metric('ubiquiti_unifi.wan.availability', count=0)
    aggregator.assert_metric('ubiquiti_unifi.wan.bandwidth.rx.rate', count=0)
    aggregator.assert_metric('ubiquiti_unifi.wan.bandwidth.tx.rate', count=0)


@pytest.mark.parametrize(
    'wan_status, expected_value',
    [
        pytest.param('error', 0, id='gateway_wan_error_emits_zero'),
        pytest.param('unknown', None, id='gateway_wan_unknown_omitted'),
    ],
)
def test_wan_health_fallback_gateway_status_handling(
    aggregator, dd_run_check, fake_http_response, instance, wan_status, expected_value
):
    register_full_site_responses(fake_http_response)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data={'meta': {'rc': 'ok'}, 'data': []})
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/health',
        json_data={
            'meta': {'rc': 'ok'},
            'data': [
                {
                    'subsystem': 'wan',
                    'status': wan_status,
                    'num_gw': 1,
                    'gw_mac': '02:00:00:00:00:01',
                    'rx_bytes-r': 1000,
                    'tx_bytes-r': 2000,
                    'isp_name': 'Example ISP',
                },
            ],
        },
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    gw_wan_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
        'wan_interface:wan1',
        'isp_name:Example ISP',
    ]
    if expected_value is None:
        aggregator.assert_metric('ubiquiti_unifi.wan.status', count=0)
    else:
        aggregator.assert_metric('ubiquiti_unifi.wan.status', value=expected_value, tags=gw_wan_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.bandwidth.rx.rate', value=8000.0, tags=gw_wan_tags)
    aggregator.assert_metric('ubiquiti_unifi.wan.bandwidth.tx.rate', value=16000.0, tags=gw_wan_tags)


@pytest.mark.parametrize(
    'speedtest_status, status_summary, expected_status',
    [
        pytest.param('Error', 3, 0, id='error_status_and_summary'),
        pytest.param('', 3, 0, id='gateway_status_summary_error'),
        pytest.param('Running', 1, None, id='running'),
        pytest.param('', None, None, id='uninitialized'),
    ],
)
def test_speedtest_error_running_and_uninitialized_skip_zeros(
    aggregator, dd_run_check, fake_http_response, instance, speedtest_status, status_summary, expected_status
):
    register_full_site_responses(fake_http_response)

    stat_health = load_fixture('stat_health.json')
    for entry in stat_health['data']:
        if entry.get('subsystem') == 'www':
            entry['speedtest_status'] = speedtest_status
            entry['xput_down'] = 0.0
            entry['xput_up'] = 0.0
            entry['speedtest_ping'] = 0
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/health', json_data=stat_health)

    stat_device = load_fixture('stat_device.json')
    gw_st = {'xput_download': 0.0, 'xput_upload': 0.0, 'latency': 0, 'server': {}}
    if status_summary is not None:
        gw_st['status_summary'] = status_summary
    stat_device['data'][0]['speedtest-status'] = gw_st
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data=stat_device)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    expected_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
        'isp_name:Example ISP',
    ]
    if expected_status is not None:
        aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.status', value=expected_status, tags=expected_tags)
    else:
        aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.status', count=0)

    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.download', count=0)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.upload', count=0)
    aggregator.assert_metric('ubiquiti_unifi.wan.speedtest.latency', count=0)


def test_poe_budget_and_storage_edge_cases(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response)

    stat_device = load_fixture('stat_device.json')
    # Gateway: add a zero-size storage volume (must emit used but skip size & utilization) and comma-sanitized tags
    stat_device['data'][0]['storage'] = [
        {
            'mount_point': '/srv',
            'name': 'Primary, Disk',
            'type': 'NVMe, Gen4',
            'size': 0,
            'used': 0,
        },
        {
            'mount_point': '/data',
            'name': 'Data',
            'type': 'SSD',
            'size': 1000,
            'used': 250,
        },
    ]
    # Switch: test multi-port string poe_power summation (4.25 + 5.75 = 10.0 out of 100W)
    stat_device['data'][1]['total_max_power'] = 100
    stat_device['data'][1]['port_table'][0]['poe_power'] = '4.25'
    stat_device['data'][1]['port_table'][1]['poe_power'] = '5.75'
    stat_device['data'][1]['port_table'][2]['poe_power'] = '0.00'
    # AP: simulate a zero-draw PoE switch budget (total_max_power=60, no port_table draw -> 0W / 0%)
    stat_device['data'][2]['total_max_power'] = 60
    stat_device['data'][2]['port_table'] = [{'port_idx': 1, 'poe_power': '0.00'}]

    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data=stat_device)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    gateway_tags = [
        *site_tags,
        'device_namespace:default',
        'device_id:020000000001',
        'device_name:Lab Gateway Pro',
        'device_type:router',
        'device_model:UDM Pro',
        'device_ip:192.0.2.1',
        'firmware_version:6.0.19',
        'unifi_device_tag:core-infra',
    ]
    switch_tags = [
        *site_tags,
        'device_namespace:default',
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
        'device_model:USW-24-PoE',
        'device_ip:192.0.2.2',
        'firmware_version:7.6.11',
        'unifi_device_tag:core-infra',
        'unifi_device_tag:floor-1',
    ]
    ap_tags = [
        *site_tags,
        'device_namespace:default',
        'device_id:020000000003',
        'device_name:Office AP Pro',
        'device_type:access_point',
        'device_model:U7 Pro XG',
        'device_ip:192.0.2.3',
        'firmware_version:8.8.14',
        'unifi_device_tag:floor-1',
    ]

    # Multi-port string PoE summation
    aggregator.assert_metric('ubiquiti_unifi.device.poe.max_power', value=100.0, tags=switch_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.poe.used_power', value=10.0, tags=switch_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.poe.utilization', value=10.0, tags=switch_tags)

    # Zero-draw PoE budget
    aggregator.assert_metric('ubiquiti_unifi.device.poe.max_power', value=60.0, tags=ap_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.poe.used_power', value=0.0, tags=ap_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.poe.utilization', value=0.0, tags=ap_tags)

    # Zero-size storage volume skips size and utilization, sanitizes commas in tags
    zero_tags = [*gateway_tags, 'mount_point:/srv', 'storage_name:Primary Disk', 'storage_type:NVMe Gen4']
    aggregator.assert_metric('ubiquiti_unifi.device.storage.used', value=0.0, tags=zero_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.storage.size', count=0, tags=zero_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.storage.utilization', count=0, tags=zero_tags)

    # Valid storage volume emits all three
    data_tags = [*gateway_tags, 'mount_point:/data', 'storage_name:Data', 'storage_type:SSD']
    aggregator.assert_metric('ubiquiti_unifi.device.storage.size', value=1000.0, tags=data_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.storage.used', value=250.0, tags=data_tags)
    aggregator.assert_metric('ubiquiti_unifi.device.storage.utilization', value=25.0, tags=data_tags)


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


@pytest.mark.parametrize(
    ('status_code', 'location'),
    [
        (302, 'https://untrusted.example/steal?token=secret'),
        (301, 'http://192.0.2.1/proxy/network/integration/v1/info'),
    ],
)
def test_authenticated_requests_disable_and_reject_redirects(
    aggregator, dd_run_check, fake_http, fake_http_response, instance, status_code, location
):
    fake_http_response(
        f'{BASE_URL}/info',
        status_code=status_code,
        headers={'Location': location},
        text='',
    )
    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    with pytest.raises(Exception, match=r'HTTPClientStatusError.*redirects are disabled') as exc_info:
        dd_run_check(check)

    assert 'test-unifi-api-key' not in str(exc_info.value)
    assert 'token=secret' not in str(exc_info.value)
    assert len(fake_http.requests) == 1
    assert fake_http.requests[0].options.get('allow_redirects') is False
    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=0, tags=['console_host:192.0.2.1'])


def test_site_inventory_unsupported_omits_metric_while_empty_emits_zero(
    aggregator, dd_run_check, fake_http_response, instance
):
    register_full_site_responses(fake_http_response)
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/wans', status_code=404, text='Not Found')
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/networks', status_code=501, text='Not Implemented')
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/wifi/broadcasts',
        json_data={'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []},
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    aggregator.assert_metric('ubiquiti_unifi.site.wans', count=0)
    aggregator.assert_metric('ubiquiti_unifi.site.networks', count=0)
    aggregator.assert_metric('ubiquiti_unifi.site.wifi_broadcasts', value=0, tags=site_tags)


@pytest.mark.parametrize('collect_client_metrics', [True, False])
def test_client_buckets_zero_on_empty_poll_and_skip_on_error(
    aggregator, dd_run_check, fake_http_response, instance, collect_client_metrics
):
    instance['collect_client_metrics'] = collect_client_metrics
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    expected_buckets = 3
    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    aggregator.assert_metric('ubiquiti_unifi.site.clients', value=1, tags=[*site_tags, 'client_type:wired'])
    aggregator.assert_metric('ubiquiti_unifi.site.clients', value=2, tags=[*site_tags, 'client_type:wireless'])
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=expected_buckets)

    # Poll 2: successful empty client response zeroes all previously observed buckets
    aggregator.reset()
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []},
    )
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.site.clients', value=0, tags=[*site_tags, 'client_type:wired'])
    aggregator.assert_metric('ubiquiti_unifi.site.clients', value=0, tags=[*site_tags, 'client_type:wireless'])
    client_count_metrics = aggregator.metrics('ubiquiti_unifi.client.count')
    assert len(client_count_metrics) == expected_buckets
    assert all(m.value == 0 for m in client_count_metrics)

    # Poll 3: failed client request emits no zero gauges
    aggregator.reset()
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/clients', status_code=500, text='Internal Server Error')
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.site.clients', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=0)


def test_client_roam_count_preserves_increment_across_ap_roaming(
    aggregator, dd_run_check, fake_http_response, instance
):
    register_full_site_responses(fake_http_response)

    ap1_client = {
        'id': 'cccccccc-cccc-4ccc-8ccc-ccccccccccc1',
        'name': 'Roaming Laptop',
        'connectedAt': '2026-04-01T12:00:00Z',
        'ipAddress': '192.0.2.50',
        'type': 'WIRELESS',
        'macAddress': '02:00:00:00:00:b1',
        'uplinkDeviceId': AP_ID,
        'access': {'type': 'DEFAULT'},
    }
    ap1_sta = {
        'mac': '02:00:00:00:00:b1',
        'is_wired': False,
        'essid': 'Corp-WiFi',
        'network': 'Corporate',
        'radio': 'na',
        'roam_count': 1,
    }
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [ap1_client]},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': [ap1_sta]})

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    base_roam_tags = [
        'console_host:192.0.2.1',
        'site:default',
        'site_name:Default',
        f'site_id:{SITE_ID}',
        'device_namespace:default',
        'client_id:cccccccc-cccc-4ccc-8ccc-ccccccccccc1',
        'client_mac:02:00:00:00:00:b1',
        'client_name:Roaming Laptop',
        'client_type:wireless',
        'client_access:default',
        'ssid:Corp-WiFi',
        'network:Corporate',
        'radio_band:5ghz',
    ]
    ap1_tags = [
        *base_roam_tags,
        'device_id:020000000003',
        'device_name:Office AP Pro',
        'device_type:access_point',
    ]
    # First observation establishes baseline without spiking
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=0.0, tags=ap1_tags)

    # Poll 2: client roams to another device (switch/second AP) and roam_count increments 1 -> 2
    aggregator.reset()
    ap2_client = {**ap1_client, 'uplinkDeviceId': SWITCH_ID}
    ap2_sta = {**ap1_sta, 'roam_count': 2}
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [ap2_client]},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': [ap2_sta]})
    dd_run_check(check)

    ap2_tags = [
        *base_roam_tags,
        'device_id:020000000002',
        'device_name:Core Switch 24 PoE',
        'device_type:switch',
    ]
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=1.0, tags=ap2_tags)

    # Poll 3: counter reset (2 -> 0) resets baseline with 0 delta; Poll 4 (0 -> 1) emits 1.0
    aggregator.reset()
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/sta',
        json_data={'meta': {'rc': 'ok'}, 'data': [{**ap2_sta, 'roam_count': 0}]},
    )
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=0.0, tags=ap2_tags)

    aggregator.reset()
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/sta',
        json_data={'meta': {'rc': 'ok'}, 'data': [{**ap2_sta, 'roam_count': 1}]},
    )
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=1.0, tags=ap2_tags)


def test_same_band_multi_radio_metrics_preserved(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response, include_stat=False)
    ap_details = load_fixture('device_details_ap.json')
    ap_details['interfaces']['radios'] = [
        {'wlanStandard': '802.11ax', 'frequencyGHz': 5, 'channelWidthMHz': 80, 'channel': 36},
        {'wlanStandard': '802.11be', 'frequencyGHz': 5, 'channelWidthMHz': 160, 'channel': 149},
    ]
    # Reversed order across stats_radios and radio_table must pair by name/channel, never position.
    ap_stats = load_fixture('device_stats_ap.json')
    ap_stats['interfaces']['radios'] = [
        {'frequencyGHz': 5, 'channel': 149, 'txRetriesPct': 9.2},
        {'frequencyGHz': 5, 'channel': 36, 'txRetriesPct': 3.5},
    ]
    stat_devices = load_fixture('stat_device.json')
    stat_devices['data'][2]['radio_table'] = [
        {'name': 'wifi2', 'radio': 'na', 'channel': 149, 'ht': '160'},
        {'name': 'wifi1', 'radio': 'na', 'channel': 36, 'ht': '80'},
    ]
    stat_devices['data'][2]['radio_table_stats'] = [
        {'name': 'wifi1', 'radio': 'na', 'state': 'RUN', 'channel': 36, 'tx_power': 20, 'user-num_sta': 6},
        {'name': 'wifi2', 'radio': 'na', 'state': 'RUN', 'channel': 149, 'tx_power': 24, 'user-num_sta': 11},
    ]
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/devices/{AP_ID}', json_data=ap_details)
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/devices/{AP_ID}/statistics/latest', json_data=ap_stats)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data=stat_devices)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/health', json_data=load_fixture('stat_health.json'))
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data=load_fixture('stat_sta.json'))

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    ap_tags = [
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
        'unifi_device_tag:floor-1',
    ]
    wifi1_tags = [*ap_tags, 'radio_band:5ghz', 'radio_name:wifi1', 'wlan_standard:802.11ax', 'channel_width_mhz:80']
    wifi2_tags = [*ap_tags, 'radio_band:5ghz', 'radio_name:wifi2', 'wlan_standard:802.11be', 'channel_width_mhz:160']

    aggregator.assert_metric('ubiquiti_unifi.radio.channel', value=36.0, tags=wifi1_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.channel', value=149.0, tags=wifi2_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.tx_retries', value=3.5, tags=wifi1_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.tx_retries', value=9.2, tags=wifi2_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.clients', value=6.0, tags=wifi1_tags)
    aggregator.assert_metric('ubiquiti_unifi.radio.clients', value=11.0, tags=wifi2_tags)

    # Ambiguous stats_radios lacking both name and channel are not misattributed onto same-band radios.
    aggregator.reset()
    ap_stats['interfaces']['radios'] = [
        {'frequencyGHz': 5, 'txRetriesPct': 3.5},
        {'frequencyGHz': 5, 'txRetriesPct': 9.2},
    ]
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/devices/{AP_ID}/statistics/latest', json_data=ap_stats)
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.radio.tx_retries', count=0)

    # Ambiguous duplicate-channel multi-radio AP: strictly 2 radio series (wifi1, wifi2),
    # no phantom radio_index series, and no duplicate NDM radio interfaces.
    aggregator.reset()
    ap_details['interfaces']['radios'] = [
        {'wlanStandard': '802.11ax', 'frequencyGHz': 5, 'channelWidthMHz': 80, 'channel': 36},
        {'wlanStandard': '802.11be', 'frequencyGHz': 5, 'channelWidthMHz': 160, 'channel': 36},
    ]
    ap_stats['interfaces']['radios'] = [
        {'frequencyGHz': 5, 'channel': 36, 'txRetriesPct': 3.5},
        {'frequencyGHz': 5, 'channel': 36, 'txRetriesPct': 9.2},
    ]
    stat_devices['data'][2]['radio_table'] = [
        {'name': 'wifi1', 'radio': 'na', 'channel': 36, 'ht': '80'},
        {'name': 'wifi2', 'radio': 'na', 'channel': 36, 'ht': '80'},
    ]
    stat_devices['data'][2]['radio_table_stats'] = [
        {'name': 'wifi1', 'radio': 'na', 'state': 'RUN', 'channel': 36, 'tx_power': 20, 'user-num_sta': 6},
        {'name': 'wifi2', 'radio': 'na', 'state': 'RUN', 'channel': 36, 'tx_power': 24, 'user-num_sta': 11},
    ]
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/devices/{AP_ID}', json_data=ap_details)
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/devices/{AP_ID}/statistics/latest', json_data=ap_stats)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data=stat_devices)
    dd_run_check(check)

    channel_metrics = aggregator.metrics('ubiquiti_unifi.radio.channel')
    assert len(channel_metrics) == 2
    assert sorted(next(t for t in m.tags if t.startswith('radio_name:')) for m in channel_metrics) == [
        'radio_name:wifi1',
        'radio_name:wifi2',
    ]
    assert all(not any(t.startswith('radio_index:') for t in m.tags) for m in channel_metrics)
    aggregator.assert_metric('ubiquiti_unifi.radio.tx_retries', count=0)

    ndm_radios = sorted(
        (iface['raw_id'], iface['index'], tuple(iface['id_tags']))
        for event in aggregator.get_event_platform_events('network-devices-metadata')
        for iface in event.get('interfaces', [])
        if iface['device_id'] == '020000000003' and iface['index'] >= 100
    )
    assert ndm_radios == [
        ('wifi1', 102, ('radio_band:5ghz', 'radio_name:wifi1')),
        ('wifi2', 104, ('radio_band:5ghz', 'radio_name:wifi2')),
    ]


def test_single_radio_identity_stable_across_stat_fallback(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response, include_stat=True)
    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    normal_channel_tags = sorted(tuple(sorted(m.tags)) for m in aggregator.metrics('ubiquiti_unifi.radio.channel'))
    normal_retries_tags = sorted(tuple(sorted(m.tags)) for m in aggregator.metrics('ubiquiti_unifi.radio.tx_retries'))
    normal_ndm_radios = sorted(
        (iface['index'], tuple(iface['id_tags']))
        for event in aggregator.get_event_platform_events('network-devices-metadata')
        for iface in event.get('interfaces', [])
        if iface['device_id'] == '020000000003' and iface['index'] >= 100
    )

    aggregator.reset()
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', status_code=500, json_data={'error': 'boom'})
    dd_run_check(check)

    fallback_channel_tags = sorted(tuple(sorted(m.tags)) for m in aggregator.metrics('ubiquiti_unifi.radio.channel'))
    fallback_retries_tags = sorted(tuple(sorted(m.tags)) for m in aggregator.metrics('ubiquiti_unifi.radio.tx_retries'))
    fallback_ndm_radios = sorted(
        (iface['index'], tuple(iface['id_tags']))
        for event in aggregator.get_event_platform_events('network-devices-metadata')
        for iface in event.get('interfaces', [])
        if iface['device_id'] == '020000000003' and iface['index'] >= 100
    )

    assert normal_channel_tags == fallback_channel_tags
    assert normal_retries_tags == fallback_retries_tags
    assert (
        normal_ndm_radios
        == fallback_ndm_radios
        == [
            (101, ('radio_band:2.4ghz',)),
            (102, ('radio_band:5ghz',)),
            (103, ('radio_band:6ghz',)),
        ]
    )


def test_device_and_vpn_buckets_zero_on_disappearance_and_skip_on_error(
    aggregator, dd_run_check, fake_http_response, instance
):
    cfg = {**instance, 'collect_stat_metrics': False}
    register_full_site_responses(fake_http_response, include_stat=False)
    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [cfg])
    dd_run_check(check)

    site_tags = ['console_host:192.0.2.1', 'site:default', 'site_name:Default']
    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=1,
        tags=[*site_tags, 'device_state:online', 'device_type:access_point'],
    )
    aggregator.assert_metric('ubiquiti_unifi.site.vpn.tunnels', value=1, tags=[*site_tags, 'vpn_type:ipsec'])

    # Poll 2: AP goes OFFLINE and last IPSec VPN tunnel is removed -> disappeared buckets zero out.
    aggregator.reset()
    updated_page2 = load_fixture('devices_page2.json')
    updated_page2['data'][0]['state'] = 'OFFLINE'
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices',
        match_options={'params': {'offset': 2, 'limit': 2}},
        json_data=updated_page2,
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/vpn/site-to-site-tunnels',
        json_data={'offset': 0, 'limit': 25, 'count': 0, 'totalCount': 0, 'data': []},
    )
    dd_run_check(check)

    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=0,
        tags=[*site_tags, 'device_state:online', 'device_type:access_point'],
    )
    aggregator.assert_metric(
        'ubiquiti_unifi.site.devices',
        value=1,
        tags=[*site_tags, 'device_state:offline', 'device_type:access_point'],
    )
    aggregator.assert_metric('ubiquiti_unifi.site.vpn.tunnels', value=0, tags=[*site_tags, 'vpn_type:ipsec'])

    # Poll 3: Endpoint failures must NOT emit synthetic zeros.
    aggregator.reset()
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/devices',
        match_options={'params': {'offset': 0, 'limit': 2}},
        status_code=500,
        json_data={'error': 'boom'},
    )
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/vpn/site-to-site-tunnels', status_code=500, json_data={'error': 'boom'}
    )
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.site.devices', count=0)
    aggregator.assert_metric('ubiquiti_unifi.site.vpn.tunnels', count=0)

    # Poll 4: HTTP 404 on optional VPN endpoint must also skip without emitting zeros.
    aggregator.reset()
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/vpn/site-to-site-tunnels', status_code=404, json_data={'error': 'not found'}
    )
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.site.vpn.tunnels', count=0)


def test_overview_dashboard_integrity():
    integration_root = Path(__file__).resolve().parents[1]
    dashboard_path = integration_root / 'assets' / 'dashboards' / 'ubiquiti_unifi_overview.json'
    manifest_path = integration_root / 'manifest.json'
    metadata_path = integration_root / 'metadata.csv'

    raw_dashboard = dashboard_path.read_text(encoding='utf-8')
    dashboard = json.loads(raw_dashboard)
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))

    assert dashboard['title'] == 'Ubiquiti UniFi overview'
    assert manifest['assets']['dashboards'] == {
        'Ubiquiti UniFi overview': 'assets/dashboards/ubiquiti_unifi_overview.json'
    }
    # Guard against querying the volatile, high-cardinality client_ip tag on client.* series
    assert 'client_ip' not in raw_dashboard

    metadata_tags_by_metric: dict[str, set[str]] = {}
    metadata_unit_metrics: set[str] = {'ubiquiti_unifi.client.snr'}
    all_metadata_tags: set[str] = set()
    with metadata_path.open(encoding='utf-8') as f:
        for row in csv.DictReader(f):
            tags = {t.strip() for t in row['sample_tags'].split(',') if t.strip()}
            metadata_tags_by_metric[row['metric_name']] = tags
            all_metadata_tags.update(tags)
            if row['unit_name'].strip():
                metadata_unit_metrics.add(row['metric_name'])

    for var in dashboard['template_variables']:
        assert var['default'] == '*'
        assert var['available_values'] == []
        assert var['prefix'] in all_metadata_tags

    valid_log_fields = {
        'status',
        'status_line',
        'timestamp',
        'content',
        '@evt.name',
        '@device_id',
        '@device_ip',
        '@network.client.ip',
        '@ubiquiti_unifi.device_name',
        '@ubiquiti_unifi.device_model',
        '@ubiquiti_unifi.device_mac',
        '@ubiquiti_unifi.firmware_version',
        '@ubiquiti_unifi.host',
        '@ubiquiti_unifi.cef.signature_id',
        '@ubiquiti_unifi.cef.severity',
    }

    nvr_group_title = 'NVR — UniFi UNVR (Optional SNMP)'
    allowed_nvr_snmp_metrics = {
        'snmp.device.reachable',
        'snmp.sysUpTimeInstance',
        'snmp.ssCpuIdle',
        'snmp.ssCpuUser',
        'snmp.ssCpuSystem',
        'snmp.laLoadInt',
        'snmp.memTotalReal',
        'snmp.memAvailReal',
        'snmp.memBuffer',
        'snmp.memCached',
        'snmp.memTotalSwap',
        'snmp.memAvailSwap',
        'snmp.ssIOSent',
        'snmp.ssIOReceive',
        'snmp.ifHCInOctets.rate',
        'snmp.ifHCOutOctets.rate',
    }
    dimensionless_nvr_snmp_metrics = {'snmp.device.reachable', 'snmp.laLoadInt'}

    def assert_valid_number_format(number_format, context: str):
        assert isinstance(number_format, dict), f'Missing number_format on {context}'
        unit = number_format.get('unit')
        assert isinstance(unit, dict), f'Missing number_format.unit on {context}'
        unit_type = unit.get('type')
        if unit_type == 'canonical_unit':
            unit_name = unit.get('unit_name')
            assert isinstance(unit_name, str) and unit_name.strip(), f'Invalid canonical_unit on {context}'
            per_unit = unit.get('per_unit_name')
            if per_unit is not None:
                assert isinstance(per_unit, str) and per_unit.strip(), f'Invalid per_unit_name on {context}'
        elif unit_type == 'custom_unit_label':
            label = unit.get('label')
            assert isinstance(label, str) and label.strip(), f'Invalid custom_unit_label on {context}'
        else:
            pytest.fail(f'Unexpected number_format unit type {unit_type!r} on {context}')

    seen_ids: set[int] = set()
    queried_metrics: set[str] = set()
    queried_nvr_snmp_metrics: set[str] = set()
    device_state_queries = 0
    metric_query_re = re.compile(r'(ubiquiti_unifi\.[a-z0-9_.]+)\{([^}]*)\}(?:\s+by\s+\{([^}]*)\})?')
    snmp_query_re = re.compile(r'(snmp\.[A-Za-z0-9_.]+)\{([^}]*)\}(?:\s+by\s+\{([^}]*)\})?')
    is_fixed_reflow = dashboard.get('reflow_type') == 'fixed'

    def validate_container_layouts(widgets, max_width: int, container_name: str):
        placed: list[tuple[int, int, int, int, int]] = []
        for widget in widgets:
            wid = widget['id']
            layout = widget.get('layout')
            assert isinstance(layout, dict), f'Missing layout on widget {wid} in {container_name}'
            for key in ('x', 'y', 'width', 'height'):
                val = layout.get(key)
                assert isinstance(val, int) and not isinstance(val, bool), (
                    f'Invalid layout.{key}={val!r} on widget {wid} in {container_name}'
                )
            x, y, width, height = layout['x'], layout['y'], layout['width'], layout['height']
            assert 0 <= x and 1 <= width and x + width <= max_width, (
                f'Out-of-bounds horizontal layout {layout} on widget {wid} in {container_name} (max_width={max_width})'
            )
            assert 0 <= y and 1 <= height, f'Out-of-bounds vertical layout {layout} on widget {wid} in {container_name}'
            for other_id, ox, oy, ow, oh in placed:
                overlaps = x < ox + ow and ox < x + width and y < oy + oh and oy < y + height
                assert not overlaps, f'Overlapping widgets {wid} {layout} and {other_id} in {container_name}'
            placed.append((wid, x, y, width, height))

    if is_fixed_reflow:
        validate_container_layouts(dashboard['widgets'], 12, 'dashboard')

    def walk(widgets, group_title=None):
        nonlocal device_state_queries
        for widget in widgets:
            widget_id = widget['id']
            assert widget_id not in seen_ids, f'Duplicate widget id: {widget_id}'
            seen_ids.add(widget_id)
            defn = widget['definition']
            if defn.get('type') == 'group':
                if is_fixed_reflow:
                    validate_container_layouts(
                        defn['widgets'],
                        widget['layout']['width'],
                        f'group {widget_id} ({defn.get("title")})',
                    )
                walk(defn['widgets'], group_title=defn.get('title'))
                continue

            for req in defn.get('requests', []):
                req_metric_tags: set[str] = set()
                query_metrics_by_name: dict[str, set[str]] = {}
                for q in req.get('queries', []):
                    if q.get('data_source') == 'metrics':
                        for m in metric_query_re.finditer(q['query']):
                            if m.group(1) in metadata_tags_by_metric:
                                req_metric_tags.update(metadata_tags_by_metric[m.group(1)])

                for q in req.get('queries', []):
                    if q.get('data_source') == 'metrics':
                        query_str = q['query']
                        q_name = q.get('name', '')
                        if group_title == nvr_group_title:
                            assert 'device_role:nvr' in query_str, f'NVR query missing device_role:nvr: {query_str}'
                            assert 'interface:enp0s1' not in query_str, (
                                f'NVR query hardcodes interface:enp0s1: {query_str}'
                            )
                            snmp_matches = list(snmp_query_re.finditer(query_str))
                            assert snmp_matches, f'Unparsed NVR SNMP query: {query_str}'
                            for m in snmp_matches:
                                metric_name = m.group(1)
                                assert metric_name in allowed_nvr_snmp_metrics, f'Unexpected NVR metric: {metric_name}'
                                queried_nvr_snmp_metrics.add(metric_name)
                                query_metrics_by_name.setdefault(q_name, set()).add(metric_name)
                            continue

                        assert not snmp_query_re.search(query_str), (
                            f'SNMP metric queried outside {nvr_group_title!r}: {query_str}'
                        )
                        if group_title in ('Clients', 'Per-client details (requires collect_client_metrics)'):
                            assert '$console_host' in query_str
                        if 'ubiquiti_unifi.device.state' in query_str:
                            assert query_str.endswith('.fill(null)')
                            device_state_queries += 1
                        matches = list(metric_query_re.finditer(query_str))
                        assert matches, f'Unparsed metric query: {query_str}'
                        for m in matches:
                            metric_name, scope_str, by_str = m.group(1), m.group(2), m.group(3)
                            assert metric_name in metadata_tags_by_metric, f'Unknown metric: {metric_name}'
                            queried_metrics.add(metric_name)
                            query_metrics_by_name.setdefault(q_name, set()).add(metric_name)
                            allowed_tags = metadata_tags_by_metric[metric_name]
                            for token in (t.strip() for t in scope_str.split(',') if t.strip()):
                                if token.startswith('$'):
                                    tag_key = token[1:]
                                else:
                                    tag_key = token.lstrip('!').split(':', 1)[0]
                                assert tag_key in allowed_tags, (
                                    f'Tag {tag_key!r} not emitted by {metric_name} in {query_str!r}'
                                )
                            if by_str:
                                # Multi-query tables outer-join rows on shared group-by tags across sibling queries.
                                by_allowed = req_metric_tags if defn.get('type') == 'query_table' else allowed_tags
                                for tag_key in (t.strip() for t in by_str.split(',') if t.strip()):
                                    assert tag_key in by_allowed, (
                                        f'Group-by tag {tag_key!r} not emitted by {metric_name} in {query_str!r}'
                                    )
                    elif q.get('data_source') == 'logs':
                        log_query = q['search']['query']
                        assert 'source:ubiquiti_unifi' in log_query
                        assert '$device_id' in log_query
                        assert '$device_name' in log_query
                        assert '$console_host' not in log_query
                        assert '$site_name' not in log_query
                        for gb in q.get('group_by', []):
                            assert gb['facet'] in valid_log_fields

                for formula in req.get('formulas', []):
                    formula_expr = formula.get('formula', '')
                    referenced_metrics: set[str] = set()
                    for q_name, q_metrics in query_metrics_by_name.items():
                        if q_name and re.search(rf'\b{re.escape(q_name)}\b', formula_expr):
                            referenced_metrics.update(q_metrics)
                    if group_title == nvr_group_title:
                        if any(m not in dimensionless_nvr_snmp_metrics for m in referenced_metrics):
                            assert_valid_number_format(
                                formula.get('number_format'),
                                f'NVR widget {widget_id} ({defn.get("title")}) formula {formula_expr!r}',
                            )
                    elif any(m in metadata_unit_metrics for m in referenced_metrics):
                        assert_valid_number_format(
                            formula.get('number_format'),
                            f'widget {widget_id} ({defn.get("title")}) formula {formula_expr!r}',
                        )

                if defn.get('type') == 'list_stream':
                    stream_query = req['query']['query_string']
                    assert 'source:ubiquiti_unifi' in stream_query
                    assert '$device_id' in stream_query
                    assert '$device_name' in stream_query
                    assert '$console_host' not in stream_query
                    assert '$site_name' not in stream_query
                    for col in req.get('columns', []):
                        assert col['field'] in valid_log_fields

    walk(dashboard['widgets'])
    assert len(queried_metrics) >= 50
    assert queried_nvr_snmp_metrics == allowed_nvr_snmp_metrics
    assert device_state_queries >= 1


def test_stat_rejection_is_per_site_and_reprobed_after_interval(
    aggregator, dd_run_check, fake_http, fake_http_response, instance, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(check_module.time, 'monotonic', lambda: clock[0])

    branch_id = '99999999-9999-4999-8999-999999999999'
    register_full_site_responses(fake_http_response)
    # A site with no internalReference falls back to its UUID, which the legacy /api/s/ route rejects.
    fake_http_response(
        f'{BASE_URL}/sites',
        json_data={
            'offset': 0,
            'limit': 2,
            'count': 2,
            'totalCount': 2,
            'data': [
                {'id': branch_id, 'name': 'Branch'},
                {'id': SITE_ID, 'internalReference': 'default', 'name': 'Default'},
            ],
        },
    )
    empty_page = {'offset': 0, 'limit': 2, 'count': 0, 'totalCount': 0, 'data': []}
    fake_http_response(f'{BASE_URL}/sites/{branch_id}/devices', json_data=empty_page)
    fake_http_response(f'{BASE_URL}/sites/{branch_id}/clients', json_data=empty_page)
    fake_http_response(f'{BASE_URL}/sites/{branch_id}/vpn/site-to-site-tunnels', json_data=empty_page)
    register_empty_site_extras(fake_http_response, site_id=branch_id, site_ref=branch_id, include_stat=False)
    fake_http_response(f'{ROOT_URL}/api/s/{branch_id}/stat/device', status_code=404, content='Not Found')

    def branch_stat_calls() -> int:
        return sum(1 for req in fake_http.requests if f'/api/s/{branch_id}/' in req.url)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])

    # Run 1: branch is rejected first, but the default site still collects /stat/* metrics.
    dd_run_check(check)
    assert len(check.warnings) == 1
    assert branch_id in check.warnings[0]
    assert branch_stat_calls() == 1
    aggregator.assert_metric('ubiquiti_unifi.wan.status', count=2)
    aggregator.assert_metric('ubiquiti_unifi.client.signal', at_least=1)

    # Run 2: within the re-probe interval the branch is skipped without warning.
    aggregator.reset()
    check.warnings.clear()
    clock[0] += STAT_REPROBE_INTERVAL - 1
    dd_run_check(check)
    assert branch_stat_calls() == 1
    assert check.warnings == []
    aggregator.assert_metric('ubiquiti_unifi.wan.status', count=2)

    # Run 3: once the interval elapses the branch is probed again.
    aggregator.reset()
    clock[0] += 2
    dd_run_check(check)
    assert branch_stat_calls() == 2
    assert len(check.warnings) == 1


def test_client_state_pruned_after_ttl(aggregator, dd_run_check, fake_http_response, instance, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(check_module.time, 'monotonic', lambda: clock[0])
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=3)

    # Clients disappear: previously seen buckets are zeroed while within the TTL.
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': []})
    aggregator.reset()
    clock[0] += CLIENT_STATE_TTL - 1
    dd_run_check(check)
    client_count_metrics = aggregator.metrics('ubiquiti_unifi.client.count')
    assert len(client_count_metrics) == 3
    assert all(m.value == 0 for m in client_count_metrics)

    # Past the TTL the client.count buckets are forgotten.
    aggregator.reset()
    clock[0] += 2
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=0)
    assert check._seen_client_count_buckets[SITE_ID] == {}


def _make_roaming_client(idx: int, roam_count: int) -> tuple[dict[str, object], dict[str, object]]:
    mac = f'02:00:00:00:01:{idx:02x}'
    cli: dict[str, object] = {
        'id': f'cccccccc-cccc-4ccc-8ccc-ccccccccc{idx:03d}',
        'name': f'Client {idx}',
        'connectedAt': '2026-04-01T12:00:00Z',
        'ipAddress': f'192.0.2.{100 + idx}',
        'type': 'WIRELESS',
        'macAddress': mac,
        'uplinkDeviceId': AP_ID,
        'access': {'type': 'DEFAULT'},
    }
    sta: dict[str, object] = {
        'mac': mac,
        'is_wired': False,
        'essid': 'Corp-WiFi',
        'network': 'Corporate',
        'radio': 'na',
        'roam_count': roam_count,
    }
    return cli, sta


def test_client_roam_count_survives_brief_gap_and_expires_after_grace_polls(
    aggregator, dd_run_check, fake_http_response, instance
):
    register_full_site_responses(fake_http_response)
    cli, sta = _make_roaming_client(1, roam_count=2)
    empty_clients = {'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []}
    empty_sta = {'meta': {'rc': 'ok'}, 'data': []}

    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [cli]},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': [sta]})

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=0.0, count=1)

    # Absent for ROAM_STATE_GRACE_POLLS (2) polls during a brief roaming gap: baseline is retained.
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/clients', json_data=empty_clients)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data=empty_sta)
    for _ in range(check_module.ROAM_STATE_GRACE_POLLS):
        aggregator.reset()
        dd_run_check(check)
        aggregator.assert_metric('ubiquiti_unifi.client.roam.count', count=0)
        assert (SITE_ID, '020000000101') in check._last_client_roam_counts

    # Client returns with incremented roam_count (2 -> 5): delta is preserved accurately.
    aggregator.reset()
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [cli]},
    )
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/sta',
        json_data={'meta': {'rc': 'ok'}, 'data': [{**sta, 'roam_count': 5}]},
    )
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=3.0, count=1)

    # Disconnected past ROAM_STATE_GRACE_POLLS empty polls: cache expires cleanly to empty.
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/clients', json_data=empty_clients)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data=empty_sta)
    for _ in range(check_module.ROAM_STATE_GRACE_POLLS + 1):
        aggregator.reset()
        dd_run_check(check)
    assert check._last_client_roam_counts == {}

    # Reconnecting after expiry establishes a fresh baseline without emitting a stale delta.
    aggregator.reset()
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [cli]},
    )
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/sta',
        json_data={'meta': {'rc': 'ok'}, 'data': [{**sta, 'roam_count': 8}]},
    )
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=0.0, count=1)


def test_client_roam_count_bounds_high_churn_inactive_entries(
    aggregator, dd_run_check, fake_http_response, instance, monkeypatch
):
    monkeypatch.setattr(check_module, 'MAX_ROAM_STATE_ENTRIES', 3)
    register_full_site_responses(fake_http_response)

    pairs = [_make_roaming_client(i, roam_count=1) for i in range(5)]
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 5, 'totalCount': 5, 'data': [c for c, _ in pairs]},
    )
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/sta',
        json_data={'meta': {'rc': 'ok'}, 'data': [s for _, s in pairs]},
    )

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    # All 5 clients are currently connected (active), so none are evicted during the active poll.
    assert len(check._last_client_roam_counts) == 5

    # 4 clients disconnect while client 4 stays connected: oldest inactive entries are evicted to cap=3.
    aggregator.reset()
    active_cli, active_sta = pairs[4]
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [active_cli]},
    )
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/sta',
        json_data={'meta': {'rc': 'ok'}, 'data': [{**active_sta, 'roam_count': 2}]},
    )
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=1.0, count=1)
    assert len(check._last_client_roam_counts) == 3
    assert (SITE_ID, '020000000104') in check._last_client_roam_counts
    assert (SITE_ID, '020000000100') not in check._last_client_roam_counts
    assert (SITE_ID, '020000000101') not in check._last_client_roam_counts

    # On a full empty poll, high-churn inactive entries remain bounded immediately.
    aggregator.reset()
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': []})
    dd_run_check(check)
    assert len(check._last_client_roam_counts) <= 3


def test_client_roam_count_preserved_on_failed_polls_and_pruned_on_removed_site(
    aggregator, dd_run_check, fake_http, fake_http_response, instance
):
    register_full_site_responses(fake_http_response)
    cli, sta = _make_roaming_client(1, roam_count=1)
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [cli]},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': [sta]})

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=0.0, count=1)

    # Repeated /clients failures must never evict roam baselines.
    fake_http.register_response(
        'GET',
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        HTTPClientConnectionError('clients unreachable'),
    )
    for _ in range(check_module.ROAM_STATE_GRACE_POLLS + 2):
        aggregator.reset()
        dd_run_check(check)
    assert (SITE_ID, '020000000101') in check._last_client_roam_counts

    # Repeated /stat/sta failures must also preserve roam baselines.
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [cli]},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', status_code=500, content='Server Error')
    for _ in range(check_module.ROAM_STATE_GRACE_POLLS + 2):
        aggregator.reset()
        dd_run_check(check)
    assert (SITE_ID, '020000000101') in check._last_client_roam_counts

    # Once both endpoints recover, the original baseline produces the exact delta (1 -> 4 = 3.0).
    aggregator.reset()
    fake_http_response(
        f'{ROOT_URL}/api/s/default/stat/sta',
        json_data={'meta': {'rc': 'ok'}, 'data': [{**sta, 'roam_count': 4}]},
    )
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=3.0, count=1)

    # When the site disappears from active site enumeration, its cached roam entries are pruned.
    aggregator.reset()
    fake_http_response(
        f'{BASE_URL}/sites',
        json_data={'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []},
    )
    dd_run_check(check)
    assert check._last_client_roam_counts == {}


def test_clients_later_page_pagination_failure_preserves_roam_state(
    aggregator, dd_run_check, fake_http, fake_http_response, instance
):
    register_full_site_responses(fake_http_response)
    cli1, sta1 = _make_roaming_client(1, roam_count=1)
    cli2, sta2 = _make_roaming_client(2, roam_count=4)
    cli3, sta3 = _make_roaming_client(3, roam_count=7)

    clients_url = f'{BASE_URL}/sites/{SITE_ID}/clients'
    sta_url = f'{ROOT_URL}/api/s/default/stat/sta'

    # Poll 1: establish baseline for client 1.
    fake_http_response(clients_url, json_data={'offset': 0, 'limit': 2, 'count': 1, 'totalCount': 1, 'data': [cli1]})
    fake_http_response(sta_url, json_data={'meta': {'rc': 'ok'}, 'data': [sta1]})
    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    assert list(check._last_client_roam_counts.keys()) == [(SITE_ID, '020000000101')]

    # Poll 2: page 1 returns churn clients 2 & 3, but page 2 fails mid-pagination.
    aggregator.reset()
    check.warnings.clear()
    fake_http.register_response(
        'GET',
        clients_url,
        FakeHTTPResponse(
            json_result={'offset': 0, 'limit': 2, 'count': 2, 'totalCount': 3, 'data': [cli2, cli3]},
        ),
        match_options={'params': {'offset': 0, 'limit': 2}},
        once=True,
    )
    fake_http.register_response(
        'GET',
        clients_url,
        HTTPClientConnectionError('page 2 timeout'),
        match_options={'params': {'offset': 2, 'limit': 2}},
        once=True,
    )
    fake_http_response(sta_url, json_data={'meta': {'rc': 'ok'}, 'data': [sta2, sta3]})
    dd_run_check(check)

    assert len(check.warnings) == 1
    aggregator.assert_metric('ubiquiti_unifi.client.connected', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', count=0)
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=0)
    aggregator.assert_metric('ubiquiti_unifi.site.clients', count=0)
    # Neither churn client was added, and client 1's baseline is untouched (missed_polls still 0).
    assert dict(check._last_client_roam_counts) == {(SITE_ID, '020000000101'): (1.0, 0)}

    # Poll 3: client 1 returns cleanly with roam_count=3 and emits the exact delta (2.0).
    aggregator.reset()
    fake_http_response(clients_url, json_data={'offset': 0, 'limit': 2, 'count': 1, 'totalCount': 1, 'data': [cli1]})
    fake_http_response(sta_url, json_data={'meta': {'rc': 'ok'}, 'data': [{**sta1, 'roam_count': 3}]})
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.roam.count', value=2.0, count=1)


def _has_enrichment_tags(tags: list[str]) -> bool:
    return any(t.startswith(('ssid:', 'radio_band:', 'network:')) for t in tags)


def test_stat_sta_404_cooldown_handoff_keeps_live_counts_and_recovers(
    aggregator, dd_run_check, fake_http_response, instance, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(check_module.time, 'monotonic', lambda: clock[0])
    register_full_site_responses(fake_http_response)
    base_clients = load_fixture('clients.json')['data']
    extra_wireless = {
        **base_clients[1],
        'id': '33333333-3333-4333-8333-333333333399',
        'name': 'Guest-Phone',
        'macAddress': '02:00:00:00:01:99',
    }
    clients_url = f'{BASE_URL}/sites/{SITE_ID}/clients'
    sta_url = f'{ROOT_URL}/api/s/default/stat/sta'
    agg_instance = {**instance, 'collect_client_metrics': False}

    # Poll 1: healthy enriched poll emits 3 enriched buckets totaling 3.
    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [agg_instance])
    dd_run_check(check)
    poll1 = aggregator.metrics('ubiquiti_unifi.client.count')
    assert len(poll1) == 3
    assert all(_has_enrichment_tags(m.tags) and m.value == 1 for m in poll1)

    # Poll 2: /stat/sta returns HTTP 404 (entering STAT_REPROBE_INTERVAL cooldown). Enriched buckets
    # immediately transition to 0 while unenriched fallback emits live counts from /clients (sum == 3).
    clock[0] += 30
    aggregator.reset()
    fake_http_response(sta_url, status_code=404, content='Not Found')
    dd_run_check(check)
    poll2 = aggregator.metrics('ubiquiti_unifi.client.count')
    poll2_enriched = [m for m in poll2 if _has_enrichment_tags(m.tags)]
    poll2_fallback = [m for m in poll2 if not _has_enrichment_tags(m.tags)]
    assert len(poll2_enriched) == 3 and all(m.value == 0 for m in poll2_enriched)
    assert sum(m.value for m in poll2_fallback) == 3
    assert sum(m.value for m in poll2) == 3

    # Poll 3: still inside 404 cooldown, a 4th client connects on /clients -> fallback immediately
    # reflects 4 live clients with no observability gap while enriched buckets stay at 0 (sum == 4).
    clock[0] += 30
    aggregator.reset()
    fake_http_response(
        clients_url,
        json_data={'offset': 0, 'limit': 25, 'count': 4, 'totalCount': 4, 'data': [*base_clients, extra_wireless]},
    )
    dd_run_check(check)
    poll3 = aggregator.metrics('ubiquiti_unifi.client.count')
    poll3_enriched = [m for m in poll3 if _has_enrichment_tags(m.tags)]
    poll3_fallback = [m for m in poll3 if not _has_enrichment_tags(m.tags)]
    assert len(poll3_enriched) == 3 and all(m.value == 0 for m in poll3_enriched)
    assert sum(m.value for m in poll3_fallback) == 4
    assert sum(m.value for m in poll3) == 4

    # Poll 4: cooldown expires and /stat/sta recovers -> enriched buckets resume emitting 3 while
    # fallback buckets transition cleanly to 0 (sum == 3, zero double-counting).
    clock[0] += STAT_REPROBE_INTERVAL + 10
    aggregator.reset()
    fake_http_response(clients_url, json_data=load_fixture('clients.json'))
    fake_http_response(sta_url, json_data=load_fixture('stat_sta.json'))
    dd_run_check(check)
    poll4 = aggregator.metrics('ubiquiti_unifi.client.count')
    poll4_enriched = [m for m in poll4 if _has_enrichment_tags(m.tags)]
    poll4_fallback = [m for m in poll4 if not _has_enrichment_tags(m.tags)]
    assert len(poll4_enriched) == 3 and all(m.value == 1 for m in poll4_enriched)
    assert len(poll4_fallback) == 2 and all(m.value == 0 for m in poll4_fallback)
    assert sum(m.value for m in poll4) == 3


def test_stat_sta_zeroed_enriched_bucket_reconnect_during_outage_and_recovery(
    aggregator, dd_run_check, fake_http_response, instance, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(check_module.time, 'monotonic', lambda: clock[0])
    register_full_site_responses(fake_http_response)
    wireless_client = load_fixture('clients.json')['data'][1]
    wireless_sta = load_fixture('stat_sta.json')['data'][1]
    clients_url = f'{BASE_URL}/sites/{SITE_ID}/clients'
    sta_url = f'{ROOT_URL}/api/s/default/stat/sta'

    # Poll 1: 1 wireless client connected with /stat/sta healthy -> enriched=1 (total 1).
    fake_http_response(
        clients_url,
        json_data={'offset': 0, 'limit': 25, 'count': 1, 'totalCount': 1, 'data': [wireless_client]},
    )
    fake_http_response(sta_url, json_data={'meta': {'rc': 'ok'}, 'data': [wireless_sta]})
    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    poll1 = aggregator.metrics('ubiquiti_unifi.client.count')
    assert len(poll1) == 1 and _has_enrichment_tags(poll1[0].tags) and poll1[0].value == 1

    # Poll 2: client disconnects while /stat/sta is healthy -> enriched zeroes to 0 (total 0).
    clock[0] += 30
    aggregator.reset()
    fake_http_response(clients_url, json_data={'offset': 0, 'limit': 25, 'count': 0, 'totalCount': 0, 'data': []})
    fake_http_response(sta_url, json_data={'meta': {'rc': 'ok'}, 'data': []})
    dd_run_check(check)
    poll2 = aggregator.metrics('ubiquiti_unifi.client.count')
    assert len(poll2) == 1 and _has_enrichment_tags(poll2[0].tags) and poll2[0].value == 0

    # Poll 3: client reconnects during /stat/sta outage -> fallback emits 1 AND already-zeroed
    # enriched bucket continues emitting 0 (no missing-sample gap for linear interpolation), total == 1.
    clock[0] += 30
    aggregator.reset()
    fake_http_response(
        clients_url,
        json_data={'offset': 0, 'limit': 25, 'count': 1, 'totalCount': 1, 'data': [wireless_client]},
    )
    fake_http_response(sta_url, status_code=500, content='Server Error')
    dd_run_check(check)
    poll3 = aggregator.metrics('ubiquiti_unifi.client.count')
    poll3_enriched = [m for m in poll3 if _has_enrichment_tags(m.tags)]
    poll3_fallback = [m for m in poll3 if not _has_enrichment_tags(m.tags)]
    assert len(poll3_enriched) == 1 and poll3_enriched[0].value == 0
    assert len(poll3_fallback) == 1 and poll3_fallback[0].value == 1
    assert sum(m.value for m in poll3) == 1

    # Poll 4: /stat/sta recovers -> enriched emits 1 (directly after 0 at Poll 3), fallback emits 0, total == 1.
    clock[0] += 30
    aggregator.reset()
    fake_http_response(sta_url, json_data={'meta': {'rc': 'ok'}, 'data': [wireless_sta]})
    dd_run_check(check)
    poll4 = aggregator.metrics('ubiquiti_unifi.client.count')
    poll4_enriched = [m for m in poll4 if _has_enrichment_tags(m.tags)]
    poll4_fallback = [m for m in poll4 if not _has_enrichment_tags(m.tags)]
    assert len(poll4_enriched) == 1 and poll4_enriched[0].value == 1
    assert len(poll4_fallback) == 1 and poll4_fallback[0].value == 0
    assert sum(m.value for m in poll4) == 1


def test_sustained_stat_sta_failure_retires_stale_enriched_buckets_after_ttl(
    aggregator, dd_run_check, fake_http_response, instance, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(check_module.time, 'monotonic', lambda: clock[0])
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    assert len(check._seen_client_count_buckets[SITE_ID]) == 3

    # /stat/sta stays unavailable past CLIENT_STATE_TTL while clients remain connected.
    clock[0] += CLIENT_STATE_TTL + 10
    aggregator.reset()
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', status_code=500, content='Server Error')
    dd_run_check(check)

    # Stale enriched buckets emit one transition 0 and retire; unenriched fallback carries the live total.
    metrics = aggregator.metrics('ubiquiti_unifi.client.count')
    enriched = [m for m in metrics if _has_enrichment_tags(m.tags)]
    fallback = [m for m in metrics if not _has_enrichment_tags(m.tags)]
    assert len(enriched) == 3 and all(m.value == 0 for m in enriched)
    assert len(fallback) == 2 and sum(m.value for m in fallback) == 3
    assert sum(m.value for m in metrics) == 3
    assert len(check._seen_client_count_buckets[SITE_ID]) == 2

    # Next poll during outage emits only unenriched fallback buckets.
    clock[0] += 30
    aggregator.reset()
    dd_run_check(check)
    next_metrics = aggregator.metrics('ubiquiti_unifi.client.count')
    assert not any(_has_enrichment_tags(m.tags) for m in next_metrics)
    assert len(next_metrics) == 2 and sum(m.value for m in next_metrics) == 3


def test_client_count_emits_transition_zero_after_ttl_outage_before_deleting(
    aggregator, dd_run_check, fake_http_response, instance, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(check_module.time, 'monotonic', lambda: clock[0])
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=3)

    # Outage / interval >= CLIENT_STATE_TTL elapses before the first empty successful poll.
    clock[0] += CLIENT_STATE_TTL + 10
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': []})
    aggregator.reset()
    dd_run_check(check)

    # First successful empty poll must emit transition zeros AND delete expired buckets.
    transition_metrics = aggregator.metrics('ubiquiti_unifi.client.count')
    assert len(transition_metrics) == 3
    assert all(m.value == 0 for m in transition_metrics)
    assert check._seen_client_count_buckets[SITE_ID] == {}

    # Subsequent empty poll emits no client.count metrics.
    aggregator.reset()
    clock[0] += 30
    dd_run_check(check)
    aggregator.assert_metric('ubiquiti_unifi.client.count', count=0)


@pytest.mark.parametrize('site_b_first', [False, True], ids=['site_a_first', 'site_b_first'])
def test_multi_site_over_capacity_roam_eviction_is_site_order_independent(
    aggregator, dd_run_check, fake_http_response, instance, monkeypatch, site_b_first
):
    monkeypatch.setattr(check_module, 'MAX_ROAM_STATE_ENTRIES', 3)
    branch_id = '99999999-9999-4999-8999-999999999999'

    register_full_site_responses(fake_http_response)
    site_a = {'id': SITE_ID, 'internalReference': 'default', 'name': 'Default'}
    site_b = {'id': branch_id, 'internalReference': 'branch', 'name': 'Branch'}
    ordered_sites = [site_b, site_a] if site_b_first else [site_a, site_b]
    fake_http_response(
        f'{BASE_URL}/sites',
        json_data={'offset': 0, 'limit': 200, 'count': 2, 'totalCount': 2, 'data': ordered_sites},
    )

    empty_page = {'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []}
    fake_http_response(f'{BASE_URL}/sites/{branch_id}/devices', json_data=empty_page)
    fake_http_response(f'{BASE_URL}/sites/{branch_id}/vpn/site-to-site-tunnels', json_data=empty_page)
    register_empty_site_extras(fake_http_response, site_id=branch_id, site_ref='branch')

    a1_cli, a1_sta = _make_roaming_client(1, roam_count=1)
    a2_cli, a2_sta = _make_roaming_client(2, roam_count=1)
    a3_cli, a3_sta = _make_roaming_client(3, roam_count=1)
    a4_cli, a4_sta = _make_roaming_client(4, roam_count=1)
    b1_cli, b1_sta = _make_roaming_client(10, roam_count=1)

    # Poll 1: Site A has A1, A2; Site B has B1 (3 active entries == cap).
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 2, 'totalCount': 2, 'data': [a1_cli, a2_cli]},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': [a1_sta, a2_sta]})
    fake_http_response(
        f'{BASE_URL}/sites/{branch_id}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [b1_cli]},
    )
    fake_http_response(f'{ROOT_URL}/api/s/branch/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': [b1_sta]})

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    assert len(check._last_client_roam_counts) == 3

    # Poll 2: B1 temporarily disappears (brief roaming gap); A1, A2 stay connected.
    aggregator.reset()
    fake_http_response(f'{BASE_URL}/sites/{branch_id}/clients', json_data=empty_page)
    fake_http_response(f'{ROOT_URL}/api/s/branch/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': []})
    dd_run_check(check)
    assert (branch_id, '02000000010A') in check._last_client_roam_counts

    # Poll 3: Site A churns (A1, A2 leave; A3, A4 join -> total 5 > cap 3) AND B1 returns with roam_count=3.
    aggregator.reset()
    fake_http_response(
        f'{BASE_URL}/sites/{SITE_ID}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 2, 'totalCount': 2, 'data': [a3_cli, a4_cli]},
    )
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': [a3_sta, a4_sta]})
    fake_http_response(
        f'{BASE_URL}/sites/{branch_id}/clients',
        json_data={'offset': 0, 'limit': 200, 'count': 1, 'totalCount': 1, 'data': [b1_cli]},
    )
    fake_http_response(
        f'{ROOT_URL}/api/s/branch/stat/sta',
        json_data={'meta': {'rc': 'ok'}, 'data': [{**b1_sta, 'roam_count': 3}]},
    )
    dd_run_check(check)

    b1_roam_metrics = [
        m
        for m in aggregator.metrics('ubiquiti_unifi.client.roam.count')
        if f'site_id:{branch_id}' in m.tags and 'client_mac:02:00:00:00:01:0a' in m.tags
    ]
    assert len(b1_roam_metrics) == 1
    assert b1_roam_metrics[0].value == 2.0
    assert set(check._last_client_roam_counts.keys()) == {
        (SITE_ID, '020000000103'),
        (SITE_ID, '020000000104'),
        (branch_id, '02000000010A'),
    }


def test_sites_listing_failure_logs_warning_and_preserves_state(aggregator, dd_run_check, fake_http_response, instance):
    register_full_site_responses(fake_http_response)

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)
    roam_snapshot = dict(check._last_client_roam_counts)
    assert roam_snapshot

    aggregator.reset()
    fake_http_response(f'{BASE_URL}/sites', status_code=500, json_data={'error': 'sites unavailable'})
    dd_run_check(check)

    aggregator.assert_metric('ubiquiti_unifi.can_connect', value=1, tags=['console_host:192.0.2.1'])
    assert any('Failed to list sites' in w for w in check.warnings)
    assert dict(check._last_client_roam_counts) == roam_snapshot


def test_wan_fallback_gateway_identity_prefers_mac_over_distinct_serial(
    aggregator, dd_run_check, fake_http_response, instance
):
    fake_http_response(f'{BASE_URL}/info', json_data=load_fixture('info.json'))
    fake_http_response(f'{BASE_URL}/sites', json_data=load_fixture('sites.json'))
    empty_page = {'offset': 0, 'limit': 200, 'count': 0, 'totalCount': 0, 'data': []}
    fake_http_response(f'{BASE_URL}/pending-devices', json_data=empty_page)
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/devices', json_data=empty_page)
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/clients', json_data=empty_page)
    fake_http_response(f'{BASE_URL}/sites/{SITE_ID}/vpn/site-to-site-tunnels', json_data=empty_page)
    register_empty_site_extras(fake_http_response)

    stat_devices = load_fixture('stat_device.json')
    stat_devices['data'][0]['serial'] = 'SN-HW-001'
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/device', json_data=stat_devices)
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/health', json_data=load_fixture('stat_health.json'))
    fake_http_response(f'{ROOT_URL}/api/s/default/stat/sta', json_data={'meta': {'rc': 'ok'}, 'data': []})

    check = UbiquitiUnifiCheck('ubiquiti_unifi', {}, [instance])
    dd_run_check(check)

    wan_status = aggregator.metrics('ubiquiti_unifi.wan.status')
    assert wan_status
    assert all('device_id:020000000001' in m.tags for m in wan_status)
    assert all('device_id:SN-HW-001' not in m.tags for m in wan_status)

    speedtest_status = aggregator.metrics('ubiquiti_unifi.wan.speedtest.status')
    assert len(speedtest_status) == 1
    assert 'device_id:020000000001' in speedtest_status[0].tags
