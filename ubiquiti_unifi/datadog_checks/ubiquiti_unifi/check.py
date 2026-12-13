# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.http_exceptions import HTTPClientError
from datadog_checks.base.utils.http_protocol import HTTPClient

from .client import UnifiClient, build_base_url
from .config_models import ConfigMixin
from .ndm_models import (
    MetadataItem,
    batch_payloads,
    create_device_metadata,
    create_interface_metadata,
    create_topology_link_metadata,
    resolve_device_serial,
    resolve_device_type,
)


def _format_frequency_band(freq: Any) -> str:
    if isinstance(freq, float) and freq.is_integer():
        return f'{int(freq)}ghz'
    return f'{freq}ghz'


def _parse_iso_timestamp(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


class UbiquitiUnifiCheck(AgentCheck, ConfigMixin):
    __NAMESPACE__ = 'ubiquiti_unifi'
    AGNOSTIC_HTTP_CLIENT = True
    HA_SUPPORTED = True

    def __init__(self, name: str, init_config: dict[str, Any], instances: list[dict[str, Any]]) -> None:
        super().__init__(name, init_config, instances)
        self._base_tags: list[str] = []
        self._client: UnifiClient | None = None
        self._site_filter: set[str] | None = None
        self.check_initializations.append(self._parse_config)

    def _parse_config(self) -> None:
        self.register_secret(self.config.api_key)
        self._base_tags = [f'console_host:{self.config.host}']
        if self.config.tags:
            self._base_tags.extend(self.config.tags)

        if self.config.sites:
            self._site_filter = {site.strip().lower() for site in self.config.sites if site.strip()}
        else:
            self._site_filter = None

        port = self.config.port if self.config.port is not None else 443
        base_path = self.config.base_path if self.config.base_path is not None else '/proxy/network'
        page_size = self.config.page_size if self.config.page_size is not None else 200
        base_url = build_base_url(self.config.host, port, base_path)
        self._client = UnifiClient(
            http=self.http,
            base_url=base_url,
            api_key=self.config.api_key,
            page_size=page_size,
        )

    def _matches_site(self, site: dict[str, Any]) -> bool:
        if not self._site_filter:
            return True
        candidates = {
            str(site.get('id') or '').lower(),
            str(site.get('internalReference') or '').lower(),
            str(site.get('name') or '').lower(),
        }
        return bool(candidates & self._site_filter)

    def check(self, _: Any) -> None:
        assert self._client is not None
        client = self._client

        try:
            info = client.get_info()
        except (HTTPClientError, ValueError) as e:
            self.gauge('can_connect', 0, tags=self._base_tags)
            self.log.error('Failed to connect to UniFi console %s: %s', self.config.host, e)
            raise

        self.gauge('can_connect', 1, tags=self._base_tags)
        app_version = info.get('applicationVersion')
        if isinstance(app_version, str) and app_version:
            self.set_metadata('version', app_version)

        self._collect_pending_devices(client)

        sites = [site for site in client.iter_sites() if self._matches_site(site)]
        ndm_items: list[MetadataItem] = []

        for site in sites:
            site_id = str(site.get('id') or '')
            if not site_id:
                continue
            site_ref = str(site.get('internalReference') or site_id)
            site_name = str(site.get('name') or site_ref)
            self._collect_site(client, site_id, site_ref, site_name, ndm_items)

        if self.config.send_ndm_metadata and ndm_items:
            namespace = self.config.namespace or 'default'
            collect_ts = int(time.time())
            for payload in batch_payloads(namespace, ndm_items, collect_timestamp=collect_ts):
                self.event_platform_event(payload.model_dump_json(exclude_none=True), 'network-devices-metadata')

    def _collect_pending_devices(self, client: UnifiClient) -> None:
        try:
            pending_count = sum(1 for _ in client.iter_pending_devices())
            self.gauge('device.pending_adoption.count', pending_count, tags=self._base_tags)
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to collect pending devices from %s: %s', self.config.host, e)

    def _collect_site(
        self,
        client: UnifiClient,
        site_id: str,
        site_ref: str,
        site_name: str,
        ndm_items: list[MetadataItem],
    ) -> None:
        site_tags = [*self._base_tags, f'site:{site_ref}', f'site_name:{site_name}']
        namespace = self.config.namespace or 'default'

        try:
            devices = list(client.iter_devices(site_id))
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to list devices for site %s: %s', site_ref, e)
            devices = []

        device_counts: Counter[tuple[str, str]] = Counter()
        for dev in devices:
            state = str(dev.get('state') or 'unknown').lower()
            dev_type = resolve_device_type(dev)
            device_counts[(state, dev_type)] += 1

        for (state, dev_type), count in device_counts.items():
            self.gauge(
                'site.devices',
                count,
                tags=[*site_tags, f'device_state:{state}', f'device_type:{dev_type}'],
            )

        device_results = self._fetch_devices_data(client, site_id, devices)

        devices_by_uuid: dict[str, dict[str, Any]] = {}
        now_ts = time.time()

        for overview, details, stats in device_results:
            merged = details if details is not None else overview
            dev_uuid = str(merged.get('id') or overview.get('id') or '')
            if dev_uuid:
                devices_by_uuid[dev_uuid] = merged

            self._submit_device_metrics(
                merged,
                stats=stats,
                site_tags=site_tags,
                namespace=namespace,
                now_ts=now_ts,
            )

            if self.config.send_ndm_metadata:
                if resolve_device_serial(merged) is None:
                    self.warning(
                        'Skipping NDM metadata for device %s: missing serial and macAddress',
                        dev_uuid or merged.get('name') or 'unknown',
                    )
                else:
                    dev_meta = create_device_metadata(
                        merged,
                        site_id=site_id,
                        site_ref=site_ref,
                        site_name=site_name,
                        namespace=namespace,
                        base_tags=self._base_tags,
                    )
                    ndm_items.append(dev_meta)

                    interfaces = merged.get('interfaces')
                    if isinstance(interfaces, dict):
                        for port in interfaces.get('ports') or ():
                            if isinstance(port, dict):
                                iface_meta = create_interface_metadata(dev_meta.id, port)
                                if iface_meta is not None:
                                    ndm_items.append(iface_meta)

        if self.config.send_ndm_metadata:
            for dev in devices_by_uuid.values():
                link = create_topology_link_metadata(dev, devices_by_uuid)
                if link is not None:
                    ndm_items.append(link)

        self._collect_site_clients(client, site_id, site_ref, site_tags)
        self._collect_site_vpn_tunnels(client, site_id, site_ref, site_tags)

    def _fetch_devices_data(
        self,
        client: UnifiClient,
        site_id: str,
        devices: list[dict[str, Any]],
    ) -> list[tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]]:
        if not devices:
            return []

        max_workers = max(1, min(self.config.max_concurrency or 10, len(devices)))
        if max_workers == 1:
            return [self._fetch_single_device(client, site_id, dev, http_client=None) for dev in devices]

        thread_local = threading.local()
        worker_clients: list[HTTPClient] = []
        clients_lock = threading.Lock()

        def get_worker_client() -> HTTPClient:
            http_client: HTTPClient | None = getattr(thread_local, 'client', None)
            if http_client is None:
                http_client = self.create_http_client()
                thread_local.client = http_client
                with clients_lock:
                    worker_clients.append(http_client)
            return http_client

        def task(dev: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
            return self._fetch_single_device(client, site_id, dev, http_client=get_worker_client())

        results_by_idx: dict[int, tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]] = {}
        try:
            with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='ubiquiti_unifi') as pool:
                future_to_idx = {pool.submit(task, dev): idx for idx, dev in enumerate(devices)}
                for future in as_completed(future_to_idx):
                    idx = future_to_idx[future]
                    try:
                        results_by_idx[idx] = future.result()
                    except Exception as e:
                        dev = devices[idx]
                        self.warning('Unexpected error polling device %s: %s', dev.get('id'), e)
                        results_by_idx[idx] = (dev, None, None)
        finally:
            for http_client in worker_clients:
                http_client.close()

        return [results_by_idx[i] for i in range(len(devices))]

    def _fetch_single_device(
        self,
        client: UnifiClient,
        site_id: str,
        overview: dict[str, Any],
        *,
        http_client: HTTPClient | None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
        dev_id = str(overview.get('id') or '')
        if not dev_id:
            return overview, None, None

        details: dict[str, Any] | None = None
        stats: dict[str, Any] | None = None

        try:
            details = client.get_device_details(site_id, dev_id, client=http_client)
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to fetch details for device %s: %s', dev_id, e)

        try:
            stats = client.get_device_statistics(site_id, dev_id, client=http_client)
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to fetch statistics for device %s: %s', dev_id, e)

        return overview, details, stats

    def _submit_device_metrics(
        self,
        device: dict[str, Any],
        *,
        stats: dict[str, Any] | None,
        site_tags: list[str],
        namespace: str,
        now_ts: float,
    ) -> None:
        serial = resolve_device_serial(device)
        name = str(device.get('name') or serial or device.get('id') or 'unknown')
        model = str(device.get('model') or '')
        ip_address = str(device.get('ipAddress') or '')
        firmware = str(device.get('firmwareVersion') or '')
        state = str(device.get('state') or 'unknown')
        device_type = resolve_device_type(device)

        dev_tags = [
            *site_tags,
            f'device_namespace:{namespace}',
            f'device_name:{name}',
            f'device_type:{device_type}',
        ]
        if serial is not None:
            dev_tags.append(f'device_id:{serial}')
        if model:
            dev_tags.append(f'device_model:{model}')
        if ip_address:
            dev_tags.append(f'device_ip:{ip_address}')
        if firmware:
            dev_tags.append(f'firmware_version:{firmware}')

        is_online = state.upper() == 'ONLINE'
        self.gauge('device.reachability', 1 if is_online else 0, tags=dev_tags)
        self.gauge('device.state', 1, tags=[*dev_tags, f'device_state:{state.lower()}'])

        updatable = device.get('firmwareUpdatable')
        if isinstance(updatable, bool):
            self.gauge('device.firmware.updatable', 1 if updatable else 0, tags=dev_tags)

        if stats:
            self._submit_device_stats(stats, dev_tags, now_ts)

        interfaces = device.get('interfaces')
        if isinstance(interfaces, dict):
            self._submit_port_metrics(interfaces.get('ports'), dev_tags)
            stats_interfaces = stats.get('interfaces') if isinstance(stats, dict) else None
            stats_radios = stats_interfaces.get('radios') if isinstance(stats_interfaces, dict) else None
            self._submit_radio_metrics(interfaces.get('radios'), stats_radios, dev_tags)

    def _submit_device_stats(self, stats: dict[str, Any], dev_tags: list[str], now_ts: float) -> None:
        numeric_map = (
            ('uptimeSec', 'device.uptime'),
            ('cpuUtilizationPct', 'device.cpu.usage'),
            ('memoryUtilizationPct', 'device.memory.usage'),
            ('loadAverage1Min', 'device.load.1m'),
            ('loadAverage5Min', 'device.load.5m'),
            ('loadAverage15Min', 'device.load.15m'),
        )
        for field, metric in numeric_map:
            value = stats.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self.gauge(metric, value, tags=dev_tags)

        hb_ts = _parse_iso_timestamp(stats.get('lastHeartbeatAt'))
        if hb_ts is not None:
            self.gauge('device.heartbeat.age', max(0.0, now_ts - hb_ts), tags=dev_tags)

        uplink = stats.get('uplink')
        if isinstance(uplink, dict):
            rx = uplink.get('rxRateBps')
            if isinstance(rx, (int, float)) and not isinstance(rx, bool):
                self.gauge('device.uplink.rx.rate', rx, tags=dev_tags)
            tx = uplink.get('txRateBps')
            if isinstance(tx, (int, float)) and not isinstance(tx, bool):
                self.gauge('device.uplink.tx.rate', tx, tags=dev_tags)

    def _submit_port_metrics(self, ports: Any, dev_tags: list[str]) -> None:
        if not isinstance(ports, list):
            return
        for port in ports:
            if not isinstance(port, dict):
                continue
            idx = port.get('idx')
            if not isinstance(idx, int):
                continue
            state = str(port.get('state') or 'unknown')
            connector = str(port.get('connector') or '')
            port_tags = [*dev_tags, f'interface:Port {idx}', f'port_idx:{idx}']
            if connector:
                port_tags.append(f'connector:{connector.lower()}')

            self.gauge(
                'interface.oper.status',
                1 if state.upper() == 'UP' else 0,
                tags=[*port_tags, f'port_state:{state.lower()}'],
            )

            speed = port.get('speedMbps')
            if isinstance(speed, (int, float)) and not isinstance(speed, bool):
                self.gauge('interface.speed', speed, tags=port_tags)

            max_speed = port.get('maxSpeedMbps')
            if isinstance(max_speed, (int, float)) and not isinstance(max_speed, bool):
                self.gauge('interface.speed.max', max_speed, tags=port_tags)

            poe = port.get('poe')
            if isinstance(poe, dict):
                poe_state = str(poe.get('state') or 'unknown')
                poe_tags = [*port_tags, f'poe_state:{poe_state.lower()}']
                poe_std = poe.get('standard')
                if isinstance(poe_std, str) and poe_std:
                    poe_tags.append(f'poe_standard:{poe_std}')
                poe_enabled = poe.get('enabled')
                if isinstance(poe_enabled, bool):
                    poe_tags.append(f'poe_enabled:{str(poe_enabled).lower()}')
                self.gauge('interface.poe.status', 1 if poe_state.upper() == 'UP' else 0, tags=poe_tags)

    def _submit_radio_metrics(self, detail_radios: Any, stats_radios: Any, dev_tags: list[str]) -> None:
        detail_by_band: dict[str, dict[str, Any]] = {}
        if isinstance(detail_radios, list):
            for radio in detail_radios:
                if isinstance(radio, dict) and radio.get('frequencyGHz') is not None:
                    detail_by_band[_format_frequency_band(radio['frequencyGHz'])] = radio

        stats_by_band: dict[str, dict[str, Any]] = {}
        if isinstance(stats_radios, list):
            for radio in stats_radios:
                if isinstance(radio, dict) and radio.get('frequencyGHz') is not None:
                    stats_by_band[_format_frequency_band(radio['frequencyGHz'])] = radio

        for band in sorted(set(detail_by_band) | set(stats_by_band)):
            detail = detail_by_band.get(band, {})
            stat = stats_by_band.get(band, {})
            radio_tags = [*dev_tags, f'radio_band:{band}']

            wlan_std = detail.get('wlanStandard')
            if isinstance(wlan_std, str) and wlan_std:
                radio_tags.append(f'wlan_standard:{wlan_std}')
            width = detail.get('channelWidthMHz')
            if isinstance(width, (int, float)) and not isinstance(width, bool):
                radio_tags.append(f'channel_width_mhz:{int(width)}')

            channel = detail.get('channel')
            if isinstance(channel, (int, float)) and not isinstance(channel, bool):
                self.gauge('radio.channel', channel, tags=radio_tags)

            retries = stat.get('txRetriesPct')
            if isinstance(retries, (int, float)) and not isinstance(retries, bool):
                self.gauge('radio.tx_retries', retries, tags=radio_tags)

    def _collect_site_clients(self, client: UnifiClient, site_id: str, site_ref: str, site_tags: list[str]) -> None:
        try:
            client_counts: Counter[str] = Counter()
            for cli in client.iter_clients(site_id):
                cli_type = str(cli.get('type') or 'unknown').lower()
                client_counts[cli_type] += 1
            for cli_type, count in client_counts.items():
                self.gauge('site.clients', count, tags=[*site_tags, f'client_type:{cli_type}'])
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to collect clients for site %s: %s', site_ref, e)

    def _collect_site_vpn_tunnels(self, client: UnifiClient, site_id: str, site_ref: str, site_tags: list[str]) -> None:
        try:
            tunnel_counts: Counter[str] = Counter()
            for tunnel in client.iter_vpn_tunnels(site_id):
                vpn_type = str(tunnel.get('type') or 'unknown').lower()
                tunnel_counts[vpn_type] += 1
            for vpn_type, count in tunnel_counts.items():
                self.gauge('site.vpn.tunnels', count, tags=[*site_tags, f'vpn_type:{vpn_type}'])
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to collect site-to-site VPN tunnels for site %s: %s', site_ref, e)
