# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import math
import threading
import time
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.http_exceptions import HTTPClientError, HTTPClientStatusError
from datadog_checks.base.utils.http_protocol import HTTPClient

from .client import UnifiClient, build_base_url, build_root_url
from .config_models import ConfigMixin
from .constants import (
    CLIENT_STATE_TTL,
    DEVICE_TAGS_REFRESH_INTERVAL,
    MAX_ROAM_STATE_ENTRIES,
    OPTIONAL_ENDPOINT_STATUS_CODES,
    ROAM_STATE_GRACE_POLLS,
    STAT_FALLBACK_STATUS_CODES,
    STAT_REPROBE_INTERVAL,
)
from .ndm_models import (
    InterfaceMetadata,
    MetadataItem,
    batch_payloads,
    create_ap_uplink_interface_metadata,
    create_device_metadata,
    create_interface_metadata,
    create_radio_interface_metadata,
    create_topology_link_metadata,
    normalize_mac_serial,
    normalize_stat_radio_band,
    pair_device_radios,
    radio_identity_tags,
    resolve_device_key,
    resolve_device_type,
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _sanitize_tag_value(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = ' '.join(value.replace(',', ' ').split())
    return cleaned or None


def _coerce_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            result = float(stripped)
        except ValueError:
            return None
    else:
        return None
    return result if math.isfinite(result) else None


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


def _index_stat_devices(stat_devices: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for item in stat_devices:
        device_key = resolve_device_key(item)
        if device_key:
            indexed[device_key.upper()] = item
        mac_serial = normalize_mac_serial(item.get('mac') or item.get('macAddress'))
        if mac_serial:
            indexed[mac_serial] = item
    return indexed


def _lookup_stat_device(
    device: dict[str, Any],
    stat_by_serial: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    if not stat_by_serial:
        return None
    device_key = resolve_device_key(device)
    if device_key and device_key.upper() in stat_by_serial:
        return stat_by_serial[device_key.upper()]
    mac_serial = normalize_mac_serial(device.get('macAddress') or device.get('mac'))
    if mac_serial and mac_serial in stat_by_serial:
        return stat_by_serial[mac_serial]
    return None


def _build_device_tags_by_id(raw_tags: list[dict[str, Any]]) -> dict[str, list[str]]:
    grouped: dict[str, set[str]] = {}
    for item in raw_tags:
        if not isinstance(item, dict):
            continue
        raw_name = item.get('name')
        if not isinstance(raw_name, str):
            continue
        name = raw_name.strip()
        if not name:
            continue
        device_ids = item.get('deviceIds')
        if not isinstance(device_ids, list):
            continue
        for dev_id in device_ids:
            if isinstance(dev_id, str) and dev_id:
                grouped.setdefault(dev_id, set()).add(name)
    return {dev_id: sorted(names) for dev_id, names in grouped.items()}


DeviceIdentity = tuple[str | None, str | None, str]
ClientCountPrefix = tuple[str | None, str | None, str | None, str]
ClientCountBucket = tuple[str | None, str | None, str | None, str, str | None, str | None, str | None]

GATEWAY_FALLBACK_CLIENT_TYPES = frozenset({'vpn', 'teleport'})


def _is_enriched_client_bucket(bucket: ClientCountBucket) -> bool:
    return bucket[4] is not None or bucket[5] is not None or bucket[6] is not None


def _device_identity_tags(namespace: str, info: DeviceIdentity | None) -> list[str]:
    if info is None:
        return []
    serial, name, dev_type = info
    tags = [f'device_namespace:{namespace}']
    if serial:
        tags.append(f'device_id:{serial}')
    if name:
        tags.append(f'device_name:{name}')
    if dev_type:
        tags.append(f'device_type:{dev_type}')
    return tags


def _select_gateway_speedtest(
    stat_devices: list[dict[str, Any]],
    gw_mac: str | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    fallback: tuple[dict[str, Any], dict[str, Any]] | None = None
    fallback_with_server: tuple[dict[str, Any], dict[str, Any]] | None = None
    for dev in stat_devices:
        st = dev.get('speedtest-status')
        if not isinstance(st, dict):
            continue
        dev_mac = normalize_mac_serial(dev.get('mac'))
        if gw_mac and dev_mac == gw_mac:
            return st, dev
        if isinstance(st.get('server'), dict) and fallback_with_server is None:
            fallback_with_server = (st, dev)
        if fallback is None:
            fallback = (st, dev)
    if fallback_with_server is not None:
        return fallback_with_server
    if fallback is not None:
        return fallback
    return None, None


def _extract_health_gw_mac(stat_health: list[dict[str, Any]]) -> str | None:
    www_mac: str | None = None
    wan_mac: str | None = None
    for entry in stat_health:
        sub = str(entry.get('subsystem') or '').strip().lower()
        if sub == 'www' and www_mac is None:
            www_mac = normalize_mac_serial(entry.get('gw_mac'))
        elif sub == 'wan' and wan_mac is None:
            wan_mac = normalize_mac_serial(entry.get('gw_mac'))
    return www_mac or wan_mac


def _resolve_site_gateway_info(
    device_info_by_serial: dict[str, DeviceIdentity],
    device_info_by_id: dict[str, DeviceIdentity],
    stat_devices: list[dict[str, Any]],
    gw_mac: str | None,
) -> DeviceIdentity | None:
    if gw_mac and gw_mac in device_info_by_serial:
        return device_info_by_serial[gw_mac]
    for info in device_info_by_id.values():
        if info[2] == 'router':
            return info
    for dev in stat_devices:
        dev_mac = normalize_mac_serial(dev.get('mac'))
        if (gw_mac and dev_mac == gw_mac) or isinstance(dev.get('wan1'), dict) or isinstance(dev.get('wan2'), dict):
            device_key = dev_mac or resolve_device_key(dev)
            if device_key and device_key.upper() in device_info_by_serial:
                return device_info_by_serial[device_key.upper()]
            return (device_key, _sanitize_tag_value(dev.get('name')), 'router')
    return None


def _index_stat_sta(stat_sta: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for item in stat_sta:
        mac_key = normalize_mac_serial(item.get('mac'))
        if mac_key:
            indexed[mac_key] = item
    return indexed


def _index_stat_ports(stat_device: dict[str, Any] | None) -> dict[int, dict[str, Any]]:
    if not isinstance(stat_device, dict):
        return {}
    ports: dict[int, dict[str, Any]] = {}
    for port in stat_device.get('port_table') or ():
        if isinstance(port, dict):
            idx = port.get('port_idx')
            if isinstance(idx, int) and not isinstance(idx, bool):
                ports[idx] = port
    return ports


class UbiquitiUnifiCheck(AgentCheck, ConfigMixin):
    __NAMESPACE__ = 'ubiquiti_unifi'
    AGNOSTIC_HTTP_CLIENT = True
    HA_SUPPORTED = True

    def __init__(self, name: str, init_config: dict[str, Any], instances: list[dict[str, Any]]) -> None:
        super().__init__(name, init_config, instances)
        self._base_tags: list[str] = []
        self._client: UnifiClient | None = None
        self._site_filter: set[str] | None = None
        # site_ref -> monotonic time its /stat/* endpoints were rejected; re-probed after STAT_REPROBE_INTERVAL.
        self._stat_unsupported_since: dict[str, float] = {}
        self._stat_sta_unsupported_since: dict[str, float] = {}
        self._last_app_version: str | None = None
        self._device_tags_by_site: dict[str, dict[str, list[str]]] = {}
        self._device_tags_last_refresh: dict[str, float] = {}
        self._seen_site_device_buckets: dict[str, set[tuple[str, str]]] = {}
        self._seen_site_vpn_types: dict[str, set[str]] = {}
        self._seen_site_client_types: dict[str, set[str]] = {}
        # site_id -> bucket -> (monotonic time last had clients, whether a transition zero was emitted).
        self._seen_client_count_buckets: dict[str, dict[ClientCountBucket, tuple[float, bool]]] = {}
        # (site_id, client_key) -> (last roam_count, consecutive missed polls).
        self._last_client_roam_counts: OrderedDict[tuple[str, str], tuple[float, int]] = OrderedDict()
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
        root_url = build_root_url(self.config.host, port, base_path)
        base_url = build_base_url(self.config.host, port, base_path)
        self._client = UnifiClient(
            http=self.http,
            base_url=base_url,
            root_url=root_url,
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
        raw_version = info.get('applicationVersion')
        app_version = raw_version if isinstance(raw_version, str) and raw_version else None
        if app_version:
            self.set_metadata('version', app_version)

        # Re-probe /stat/* support whenever the console applicationVersion changes.
        if app_version != self._last_app_version:
            if self._last_app_version is not None:
                self._stat_unsupported_since.clear()
                self._stat_sta_unsupported_since.clear()
            self._last_app_version = app_version

        self._collect_pending_devices(client)

        try:
            sites = [site for site in client.iter_sites() if self._matches_site(site)]
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to list sites for UniFi console %s: %s', self.config.host, e)
            return
        active_site_ids: set[str] = set()
        polled_roam_sites: set[str] = set()
        ndm_items: list[MetadataItem] = []

        for site in sites:
            site_id = str(site.get('id') or '')
            if not site_id:
                continue
            active_site_ids.add(site_id)
            site_ref = str(site.get('internalReference') or site_id)
            site_name = str(site.get('name') or site_ref)
            if self._collect_site(client, site_id, site_ref, site_name, ndm_items):
                polled_roam_sites.add(site_id)

        for roam_key in list(self._last_client_roam_counts):
            if roam_key[0] not in active_site_ids:
                del self._last_client_roam_counts[roam_key]

        self._enforce_roam_state_cap(polled_roam_sites)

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

    @staticmethod
    def _stat_rejected(unsupported_since: dict[str, float], site_ref: str) -> bool:
        rejected_at = unsupported_since.get(site_ref)
        if rejected_at is None:
            return False
        if time.monotonic() - rejected_at < STAT_REPROBE_INTERVAL:
            return True
        del unsupported_since[site_ref]
        return False

    def _warn_stat_rejected(self, site_ref: str, endpoint: str, status_code: int, fallback: str) -> None:
        self.warning(
            'UniFi console %s rejected /api/s/%s/stat/%s with HTTP %s; %s for this site. '
            'Retrying in %s seconds or when applicationVersion changes.',
            self.config.host,
            site_ref,
            endpoint,
            status_code,
            fallback,
            STAT_REPROBE_INTERVAL,
        )

    def _fetch_site_stat_data(
        self,
        client: UnifiClient,
        site_ref: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if not self.config.collect_stat_metrics or self._stat_rejected(self._stat_unsupported_since, site_ref):
            return [], []

        stat_devices: list[dict[str, Any]] = []
        stat_health: list[dict[str, Any]] = []

        try:
            stat_devices = client.get_stat_devices(site_ref)
        except HTTPClientStatusError as e:
            if e.response is not None and e.response.status_code in STAT_FALLBACK_STATUS_CODES:
                self._stat_unsupported_since[site_ref] = time.monotonic()
                self._warn_stat_rejected(
                    site_ref, 'device', e.response.status_code, 'falling back to Official Integration API'
                )
                return [], []
            self.warning('Failed to fetch /stat/device for site %s: %s', site_ref, e)
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to fetch /stat/device for site %s: %s', site_ref, e)

        try:
            stat_health = client.get_stat_health(site_ref)
        except HTTPClientStatusError as e:
            if e.response is not None and e.response.status_code in STAT_FALLBACK_STATUS_CODES:
                self._stat_unsupported_since[site_ref] = time.monotonic()
                self._warn_stat_rejected(
                    site_ref, 'health', e.response.status_code, 'falling back to Official Integration API'
                )
                return stat_devices, []
            self.warning('Failed to fetch /stat/health for site %s: %s', site_ref, e)
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to fetch /stat/health for site %s: %s', site_ref, e)

        return stat_devices, stat_health

    def _fetch_site_stat_sta(
        self,
        client: UnifiClient,
        site_ref: str,
    ) -> list[dict[str, Any]] | None:
        # Fetched whenever /stat/* is enabled: client.count uses it for SSID, band, and network buckets
        # even when per-client metrics are disabled.
        if (
            not self.config.collect_stat_metrics
            or self._stat_rejected(self._stat_unsupported_since, site_ref)
            or self._stat_rejected(self._stat_sta_unsupported_since, site_ref)
        ):
            return None

        try:
            return client.get_stat_sta(site_ref)
        except HTTPClientStatusError as e:
            if e.response is not None and e.response.status_code in STAT_FALLBACK_STATUS_CODES:
                self._stat_sta_unsupported_since[site_ref] = time.monotonic()
                self._warn_stat_rejected(
                    site_ref, 'sta', e.response.status_code, 'skipping enriched client stat metrics'
                )
                return None
            self.warning('Failed to fetch /stat/sta for site %s: %s', site_ref, e)
            return None
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to fetch /stat/sta for site %s: %s', site_ref, e)
            return None

    def _get_site_device_tags(
        self,
        client: UnifiClient,
        site_id: str,
        site_ref: str,
    ) -> dict[str, list[str]]:
        now = time.monotonic()
        last_refresh = self._device_tags_last_refresh.get(site_id)
        if last_refresh is not None and now - last_refresh < DEVICE_TAGS_REFRESH_INTERVAL:
            return self._device_tags_by_site.get(site_id, {})

        try:
            raw_tags = client.get_device_tags(site_id)
        except HTTPClientStatusError as e:
            if e.response is not None and (
                e.response.status_code in OPTIONAL_ENDPOINT_STATUS_CODES or e.response.status_code in (401, 403)
            ):
                self.log.debug(
                    'UniFi console %s returned HTTP %s for /sites/%s/device-tags; skipping custom device tags.',
                    self.config.host,
                    e.response.status_code,
                    site_ref,
                )
                self._device_tags_by_site[site_id] = {}
                self._device_tags_last_refresh[site_id] = now
                return {}
            self.warning('Failed to fetch device tags for site %s: %s', site_ref, e)
            return self._device_tags_by_site.get(site_id, {})
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to fetch device tags for site %s: %s', site_ref, e)
            return self._device_tags_by_site.get(site_id, {})

        tags_by_device = _build_device_tags_by_id(raw_tags)
        self._device_tags_by_site[site_id] = tags_by_device
        self._device_tags_last_refresh[site_id] = now
        return tags_by_device

    def _collect_site(
        self,
        client: UnifiClient,
        site_id: str,
        site_ref: str,
        site_name: str,
        ndm_items: list[MetadataItem],
    ) -> bool:
        site_tags = [*self._base_tags, f'site:{site_ref}', f'site_name:{site_name}']
        namespace = self.config.namespace or 'default'

        devices_collected = False
        try:
            devices = list(client.iter_devices(site_id))
            devices_collected = True
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to list devices for site %s: %s', site_ref, e)
            devices = []

        if devices_collected:
            device_counts: Counter[tuple[str, str]] = Counter()
            for dev in devices:
                state = str(dev.get('state') or 'unknown').lower()
                dev_type = resolve_device_type(dev)
                device_counts[(state, dev_type)] += 1

            seen_device_buckets = self._seen_site_device_buckets.setdefault(site_id, set())
            seen_device_buckets.update(device_counts.keys())
            for state, dev_type in sorted(seen_device_buckets):
                self.gauge(
                    'site.devices',
                    device_counts.get((state, dev_type), 0),
                    tags=[*site_tags, f'device_state:{state}', f'device_type:{dev_type}'],
                )

        device_tags_by_id = self._get_site_device_tags(client, site_id, site_ref)
        stat_devices_list, stat_health_list = self._fetch_site_stat_data(client, site_ref)
        stat_by_serial = _index_stat_devices(stat_devices_list)

        device_results = self._fetch_devices_data(client, site_id, devices)

        devices_by_uuid: dict[str, dict[str, Any]] = {}
        devices_by_serial: dict[str, dict[str, Any]] = {}
        device_info_by_id: dict[str, DeviceIdentity] = {}
        device_info_by_serial: dict[str, DeviceIdentity] = {}
        merged_with_stat: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        interfaces_by_key: dict[tuple[str, int], InterfaceMetadata] = {}
        now_ts = time.time()

        for overview, details, stats in device_results:
            merged = details if details is not None else overview
            stat_device = _lookup_stat_device(merged, stat_by_serial)
            merged_with_stat.append((merged, stat_device))

            serial = resolve_device_key(merged)
            dev_identity: DeviceIdentity = (
                serial,
                _sanitize_tag_value(merged.get('name')),
                resolve_device_type(merged),
            )

            dev_uuid = str(merged.get('id') or overview.get('id') or '')
            if dev_uuid:
                devices_by_uuid[dev_uuid] = merged
                device_info_by_id[dev_uuid] = dev_identity

            if serial:
                devices_by_serial[serial.upper()] = merged
                device_info_by_serial[serial.upper()] = dev_identity
            mac_key = normalize_mac_serial(merged.get('macAddress'))
            if mac_key and mac_key not in device_info_by_serial:
                device_info_by_serial[mac_key] = dev_identity
            mac_serial = normalize_mac_serial(merged.get('macAddress') or merged.get('mac'))
            if mac_serial:
                devices_by_serial[mac_serial] = merged

            dev_custom_tags = device_tags_by_id.get(dev_uuid, []) if dev_uuid else []

            self._submit_device_metrics(
                merged,
                stats=stats,
                stat_device=stat_device,
                site_tags=site_tags,
                namespace=namespace,
                now_ts=now_ts,
                device_tags=dev_custom_tags,
            )

            if self.config.send_ndm_metadata:
                if serial is None:
                    self.warning(
                        'Skipping NDM metadata for device %s: missing serial and macAddress',
                        dev_uuid or merged.get('name') or 'unknown',
                    )
                else:
                    raw_stat_serial = stat_device.get('serial') if isinstance(stat_device, dict) else None
                    dev_meta = create_device_metadata(
                        merged,
                        site_id=site_id,
                        site_ref=site_ref,
                        site_name=site_name,
                        namespace=namespace,
                        base_tags=self._base_tags,
                        console_host=self.config.host,
                        network_version=self._last_app_version,
                        device_tags=dev_custom_tags,
                        real_serial=raw_stat_serial if isinstance(raw_stat_serial, str) else None,
                    )
                    ndm_items.append(dev_meta)

                    stat_ports_by_idx = _index_stat_ports(stat_device)
                    interfaces = merged.get('interfaces')
                    official_ports = interfaces.get('ports') if isinstance(interfaces, dict) else None
                    emitted_physical_port = False

                    if isinstance(official_ports, list) and official_ports:
                        for port in official_ports:
                            if isinstance(port, dict):
                                idx = port.get('idx')
                                stat_port = stat_ports_by_idx.get(idx) if isinstance(idx, int) else None
                                iface_meta = create_interface_metadata(dev_meta.id, port, stat_port=stat_port)
                                if iface_meta is not None:
                                    ndm_items.append(iface_meta)
                                    if iface_meta.index is not None:
                                        interfaces_by_key[(dev_meta.id, iface_meta.index)] = iface_meta
                                    emitted_physical_port = True

                    if not emitted_physical_port and stat_device is not None:
                        ap_uplink_iface = create_ap_uplink_interface_metadata(
                            dev_meta.id,
                            stat_device,
                            device_mac=merged.get('macAddress'),
                        )
                        if ap_uplink_iface is not None:
                            ndm_items.append(ap_uplink_iface)
                            if ap_uplink_iface.index is not None:
                                interfaces_by_key[(dev_meta.id, ap_uplink_iface.index)] = ap_uplink_iface

                    detail_radios = interfaces.get('radios') if isinstance(interfaces, dict) else None
                    is_online = str(merged.get('state') or '').upper() == 'ONLINE'
                    radio_ifaces = create_radio_interface_metadata(
                        dev_meta.id,
                        detail_radios=detail_radios,
                        stat_device=stat_device,
                        is_device_online=is_online,
                    )
                    for radio_iface in radio_ifaces:
                        ndm_items.append(radio_iface)
                        if radio_iface.index is not None:
                            interfaces_by_key[(dev_meta.id, radio_iface.index)] = radio_iface

        if self.config.send_ndm_metadata:
            seen_link_ids: set[str] = set()
            for dev, stat_device in merged_with_stat:
                link = create_topology_link_metadata(
                    dev,
                    stat_device=stat_device,
                    devices_by_uuid=devices_by_uuid,
                    devices_by_serial=devices_by_serial,
                    interfaces_by_key=interfaces_by_key,
                )
                if link is not None and link.id not in seen_link_ids:
                    seen_link_ids.add(link.id)
                    ndm_items.append(link)

        health_gw_mac = _extract_health_gw_mac(stat_health_list)
        site_gateway_info = _resolve_site_gateway_info(
            device_info_by_serial,
            device_info_by_id,
            stat_devices_list,
            health_gw_mac,
        )

        stat_sta = self._fetch_site_stat_sta(client, site_ref)
        stat_sta_by_mac = _index_stat_sta(stat_sta) if stat_sta is not None else {}
        roam_polled = self._collect_site_clients(
            client,
            site_id,
            site_ref,
            site_tags,
            namespace=namespace,
            device_info_by_id=device_info_by_id,
            site_gateway_info=site_gateway_info,
            stat_sta_by_mac=stat_sta_by_mac,
            stat_sta_available=stat_sta is not None,
            now_ts=now_ts,
        )
        self._collect_site_vpn_tunnels(client, site_id, site_ref, site_tags)
        self._collect_site_inventory_counts(client, site_id, site_ref, site_tags)

        if stat_devices_list or stat_health_list:
            self._submit_stat_health_and_wan_metrics(
                stat_devices_list,
                stat_health_list,
                site_tags,
                namespace=namespace,
                device_info_by_serial=device_info_by_serial,
                site_gateway_info=site_gateway_info,
            )

        return roam_polled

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
        stat_device: dict[str, Any] | None,
        site_tags: list[str],
        namespace: str,
        now_ts: float,
        device_tags: list[str] | None = None,
    ) -> None:
        serial = resolve_device_key(device)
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
        if device_tags:
            for tag_name in device_tags:
                dev_tags.append(f'unifi_device_tag:{tag_name}')

        is_online = state.upper() == 'ONLINE'
        self.gauge('device.reachability', 1 if is_online else 0, tags=dev_tags)
        self.gauge('device.state', 1, tags=[*dev_tags, f'device_state:{state.lower()}'])

        updatable = device.get('firmwareUpdatable')
        if isinstance(updatable, bool):
            self.gauge('device.firmware.updatable', 1 if updatable else 0, tags=dev_tags)

        self._submit_device_stats(stats, stat_device, dev_tags, now_ts)

        if stat_device is not None:
            self._submit_hardware_metrics(stat_device, dev_tags)

        interfaces = device.get('interfaces')
        official_ports = interfaces.get('ports') if isinstance(interfaces, dict) else None
        stat_ports_by_idx = _index_stat_ports(stat_device)

        if isinstance(official_ports, list) and official_ports:
            self._submit_port_metrics(official_ports, stat_ports_by_idx, dev_tags)
        elif stat_device is not None:
            self._submit_ap_uplink_port_metrics(stat_device, dev_tags)

        detail_radios = interfaces.get('radios') if isinstance(interfaces, dict) else None
        stats_interfaces = stats.get('interfaces') if isinstance(stats, dict) else None
        stats_radios = stats_interfaces.get('radios') if isinstance(stats_interfaces, dict) else None
        self._submit_radio_metrics(detail_radios, stats_radios, stat_device, dev_tags)

    def _submit_device_stats(
        self,
        stats: dict[str, Any] | None,
        stat_device: dict[str, Any] | None,
        dev_tags: list[str],
        now_ts: float,
    ) -> None:
        stats_dict = _as_dict(stats)
        stat_dev = _as_dict(stat_device)
        sys_stats = _as_dict(stat_dev.get('system-stats'))

        # Consistent core metrics across every device (Official API primary, /stat/device fallback).
        uptime = _coerce_float(stats_dict.get('uptimeSec'))
        if uptime is None:
            uptime = _coerce_float(stat_dev.get('uptime'))
        if uptime is None:
            uptime = _coerce_float(sys_stats.get('uptime'))
        if uptime is not None:
            self.gauge('device.uptime', uptime, tags=dev_tags)

        cpu = _coerce_float(stats_dict.get('cpuUtilizationPct'))
        if cpu is None:
            cpu = _coerce_float(sys_stats.get('cpu'))
        if cpu is not None:
            self.gauge('device.cpu.usage', cpu, tags=dev_tags)

        mem = _coerce_float(stats_dict.get('memoryUtilizationPct'))
        if mem is None:
            mem = _coerce_float(sys_stats.get('mem'))
        if mem is not None:
            self.gauge('device.memory.usage', mem, tags=dev_tags)

        for field, metric in (
            ('loadAverage1Min', 'device.load.1m'),
            ('loadAverage5Min', 'device.load.5m'),
            ('loadAverage15Min', 'device.load.15m'),
        ):
            value = _coerce_float(stats_dict.get(field))
            if value is not None:
                self.gauge(metric, value, tags=dev_tags)

        hb_ts = _parse_iso_timestamp(stats_dict.get('lastHeartbeatAt'))
        if hb_ts is not None:
            self.gauge('device.heartbeat.age', max(0.0, now_ts - hb_ts), tags=dev_tags)

        uplink = _as_dict(stats_dict.get('uplink'))
        stat_uplink = _as_dict(stat_dev.get('uplink'))
        wan1 = _as_dict(stat_dev.get('wan1'))

        rx_rate = _coerce_float(uplink.get('rxRateBps'))
        if rx_rate is None:
            rx_rate = _coerce_float(stat_uplink.get('rx_rate'))
        if rx_rate is None:
            rx_bytes_r = _coerce_float(stat_uplink.get('rx_bytes-r'))
            if rx_bytes_r is None:
                rx_bytes_r = _coerce_float(wan1.get('rx_bytes-r'))
            if rx_bytes_r is not None:
                rx_rate = rx_bytes_r * 8.0
        if rx_rate is not None:
            self.gauge('device.uplink.rx.rate', rx_rate, tags=dev_tags)

        tx_rate = _coerce_float(uplink.get('txRateBps'))
        if tx_rate is None:
            tx_rate = _coerce_float(stat_uplink.get('tx_rate'))
        if tx_rate is None:
            tx_bytes_r = _coerce_float(stat_uplink.get('tx_bytes-r'))
            if tx_bytes_r is None:
                tx_bytes_r = _coerce_float(wan1.get('tx_bytes-r'))
            if tx_bytes_r is not None:
                tx_rate = tx_bytes_r * 8.0
        if tx_rate is not None:
            self.gauge('device.uplink.tx.rate', tx_rate, tags=dev_tags)

    def _submit_hardware_metrics(self, stat_device: dict[str, Any], dev_tags: list[str]) -> None:
        temperatures = stat_device.get('temperatures')
        emitted_temp = False
        if isinstance(temperatures, list):
            for sensor in temperatures:
                if not isinstance(sensor, dict):
                    continue
                val = _coerce_float(sensor.get('value'))
                if val is None:
                    continue
                sensor_name = str(sensor.get('name') or 'unknown').strip().lower()
                sensor_type = str(sensor.get('type') or 'unknown').strip().lower()
                self.gauge(
                    'device.temperature',
                    val,
                    tags=[*dev_tags, f'sensor_name:{sensor_name}', f'sensor_type:{sensor_type}'],
                )
                emitted_temp = True

        if not emitted_temp:
            general_temp = _coerce_float(stat_device.get('general_temperature'))
            if general_temp is not None:
                self.gauge(
                    'device.temperature',
                    general_temp,
                    tags=[*dev_tags, 'sensor_name:general', 'sensor_type:general'],
                )

        fan_level = _coerce_float(stat_device.get('fan_level'))
        if fan_level is not None:
            self.gauge('device.fan.level', fan_level, tags=dev_tags)

        overheating = stat_device.get('overheating')
        if isinstance(overheating, bool):
            self.gauge('device.hardware.status', 0 if overheating else 1, tags=dev_tags)

        max_power = _coerce_float(stat_device.get('total_max_power'))
        if max_power is not None and max_power > 0:
            raw_ports = stat_device.get('port_table')
            used_power = 0.0
            if isinstance(raw_ports, list):
                for port in raw_ports:
                    if not isinstance(port, dict):
                        continue
                    port_power = _coerce_float(port.get('poe_power'))
                    if port_power is not None and port_power >= 0:
                        used_power += port_power
            self.gauge('device.poe.max_power', max_power, tags=dev_tags)
            self.gauge('device.poe.used_power', used_power, tags=dev_tags)
            self.gauge('device.poe.utilization', (used_power / max_power) * 100.0, tags=dev_tags)

        storage_entries = stat_device.get('storage')
        if isinstance(storage_entries, list):
            for entry in storage_entries:
                if not isinstance(entry, dict):
                    continue
                storage_tags = list(dev_tags)
                mount_point = _sanitize_tag_value(entry.get('mount_point'))
                if mount_point:
                    storage_tags.append(f'mount_point:{mount_point}')
                storage_name = _sanitize_tag_value(entry.get('name'))
                if storage_name:
                    storage_tags.append(f'storage_name:{storage_name}')
                storage_type = _sanitize_tag_value(entry.get('type'))
                if storage_type:
                    storage_tags.append(f'storage_type:{storage_type}')

                size = _coerce_float(entry.get('size'))
                used = _coerce_float(entry.get('used'))
                if size is not None and size > 0:
                    self.gauge('device.storage.size', size, tags=storage_tags)
                if used is not None and used >= 0:
                    self.gauge('device.storage.used', used, tags=storage_tags)
                if size is not None and size > 0 and used is not None and used >= 0:
                    self.gauge('device.storage.utilization', (used / size) * 100.0, tags=storage_tags)

    def _submit_port_metrics(
        self,
        ports: list[Any],
        stat_ports_by_idx: dict[int, dict[str, Any]],
        dev_tags: list[str],
    ) -> None:
        for port in ports:
            if not isinstance(port, dict):
                continue
            idx = port.get('idx')
            if not isinstance(idx, int) or isinstance(idx, bool):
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

            speed = _coerce_float(port.get('speedMbps'))
            if speed is not None:
                self.gauge('interface.speed', speed, tags=port_tags)

            max_speed = _coerce_float(port.get('maxSpeedMbps'))
            if max_speed is not None:
                self.gauge('interface.speed.max', max_speed, tags=port_tags)

            poe = port.get('poe')
            is_poe_capable = isinstance(poe, dict)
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

            stat_port = stat_ports_by_idx.get(idx)
            if stat_port is not None:
                self._submit_stat_port_metrics(
                    stat_port,
                    port_tags,
                    speed_mbps=speed,
                    is_poe_capable=is_poe_capable,
                )

    def _submit_ap_uplink_port_metrics(self, stat_device: dict[str, Any], dev_tags: list[str]) -> None:
        uplink = stat_device.get('uplink')
        if not isinstance(uplink, dict):
            return
        idx = uplink.get('port_idx')
        if not isinstance(idx, int) or isinstance(idx, bool) or idx <= 0:
            return

        port_tags = [*dev_tags, f'interface:Port {idx}', f'port_idx:{idx}']
        up = uplink.get('up')
        if isinstance(up, bool):
            state_str = 'up' if up else 'down'
            self.gauge('interface.oper.status', 1 if up else 0, tags=[*port_tags, f'port_state:{state_str}'])

        speed = _coerce_float(uplink.get('speed'))
        if speed is not None and speed > 0:
            self.gauge('interface.speed', speed, tags=port_tags)

        max_speed = _coerce_float(uplink.get('max_speed'))
        if max_speed is not None and max_speed > 0:
            self.gauge('interface.speed.max', max_speed, tags=port_tags)

        self._submit_stat_port_metrics(
            uplink,
            port_tags,
            speed_mbps=speed,
            is_poe_capable=False,
            default_admin_enabled=True,
        )

    def _submit_stat_port_metrics(
        self,
        stat_port: dict[str, Any],
        port_tags: list[str],
        *,
        speed_mbps: float | None,
        is_poe_capable: bool,
        default_admin_enabled: bool | None = None,
    ) -> None:
        enable = stat_port.get('enable')
        if isinstance(enable, bool):
            self.gauge('interface.admin.status', 1 if enable else 0, tags=port_tags)
        elif default_admin_enabled is not None:
            self.gauge('interface.admin.status', 1 if default_admin_enabled else 0, tags=port_tags)

        rx_bytes_r = _coerce_float(stat_port.get('rx_bytes-r'))
        tx_bytes_r = _coerce_float(stat_port.get('tx_bytes-r'))
        if rx_bytes_r is not None:
            self.gauge('interface.bandwidth.rx.rate', rx_bytes_r * 8.0, tags=port_tags)
        if tx_bytes_r is not None:
            self.gauge('interface.bandwidth.tx.rate', tx_bytes_r * 8.0, tags=port_tags)

        for field, metric in (
            ('rx_bytes', 'interface.bandwidth.rx.count'),
            ('tx_bytes', 'interface.bandwidth.tx.count'),
            ('rx_packets', 'interface.packets.rx.count'),
            ('tx_packets', 'interface.packets.tx.count'),
            ('rx_errors', 'interface.errors.rx'),
            ('tx_errors', 'interface.errors.tx'),
            ('rx_dropped', 'interface.drops.rx'),
            ('tx_dropped', 'interface.drops.tx'),
        ):
            val = _coerce_float(stat_port.get(field))
            if val is not None and val >= 0:
                self.monotonic_count(metric, val, tags=port_tags)

        effective_speed = speed_mbps
        if effective_speed is None or effective_speed <= 0:
            stat_speed = _coerce_float(stat_port.get('speed'))
            if stat_speed is not None and stat_speed > 0:
                effective_speed = stat_speed

        if effective_speed is not None and effective_speed > 0:
            link_bps = effective_speed * 1_000_000.0
            if rx_bytes_r is not None:
                self.gauge('interface.utilization.rx', (rx_bytes_r * 8.0 / link_bps) * 100.0, tags=port_tags)
            if tx_bytes_r is not None:
                self.gauge('interface.utilization.tx', (tx_bytes_r * 8.0 / link_bps) * 100.0, tags=port_tags)

        if is_poe_capable or stat_port.get('port_poe') is True:
            poe_power = _coerce_float(stat_port.get('poe_power'))
            if poe_power is not None:
                self.gauge('interface.poe.power', poe_power, tags=port_tags)

    def _submit_radio_metrics(
        self,
        detail_radios: Any,
        stats_radios: Any,
        stat_device: dict[str, Any] | None,
        dev_tags: list[str],
    ) -> None:
        for radio in pair_device_radios(detail_radios, stats_radios, stat_device):
            detail = radio.detail
            stat = radio.stat
            rtable = radio.rtable
            rstat = radio.rstat

            radio_tags = [*dev_tags, *radio_identity_tags(radio)]

            wlan_std = detail.get('wlanStandard')
            if isinstance(wlan_std, str) and wlan_std:
                radio_tags.append(f'wlan_standard:{wlan_std}')

            width = _coerce_float(detail.get('channelWidthMHz'))
            if width is None:
                width = _coerce_float(rtable.get('ht'))
            if width is not None:
                radio_tags.append(f'channel_width_mhz:{int(width)}')
                self.gauge('radio.channel_width', width, tags=radio_tags)

            channel = _coerce_float(detail.get('channel'))
            if channel is None:
                channel = _coerce_float(rstat.get('channel'))
            if channel is not None:
                self.gauge('radio.channel', channel, tags=radio_tags)

            retries = _coerce_float(stat.get('txRetriesPct'))
            if retries is not None:
                self.gauge('radio.tx_retries', retries, tags=radio_tags)

            if rstat:
                users = _coerce_float(rstat.get('user-num_sta'))
                if users is not None:
                    self.gauge('radio.clients', users, tags=radio_tags)

                guests = _coerce_float(rstat.get('guest-num_sta'))
                if guests is not None:
                    self.gauge('radio.guest_clients', guests, tags=radio_tags)

                cu_total = _coerce_float(rstat.get('cu_total'))
                cu_self_rx = _coerce_float(rstat.get('cu_self_rx'))
                cu_self_tx = _coerce_float(rstat.get('cu_self_tx'))
                if cu_total is not None:
                    self.gauge('radio.channel_utilization', cu_total, tags=radio_tags)
                if cu_self_rx is not None:
                    self.gauge('radio.channel_utilization.self_rx', cu_self_rx, tags=radio_tags)
                if cu_self_tx is not None:
                    self.gauge('radio.channel_utilization.self_tx', cu_self_tx, tags=radio_tags)
                if cu_total is not None and cu_self_rx is not None and cu_self_tx is not None:
                    interference = max(0.0, cu_total - cu_self_rx - cu_self_tx)
                    self.gauge('radio.channel_utilization.interference', interference, tags=radio_tags)

                satisfaction = _coerce_float(rstat.get('satisfaction'))
                if satisfaction is not None and satisfaction >= 0:
                    self.gauge('radio.satisfaction', satisfaction, tags=radio_tags)

                tx_power = _coerce_float(rstat.get('tx_power'))
                if tx_power is not None:
                    self.gauge('radio.tx_power', tx_power, tags=radio_tags)

    def _emit_client_count(
        self,
        bucket: ClientCountBucket,
        count: int,
        base_client_tags: list[str],
    ) -> None:
        dev_serial, dev_name, dev_type, cli_type, radio_band, essid, network = bucket
        bucket_tags = [*base_client_tags]
        if dev_serial:
            bucket_tags.append(f'device_id:{dev_serial}')
        if dev_name:
            bucket_tags.append(f'device_name:{dev_name}')
        if dev_type:
            bucket_tags.append(f'device_type:{dev_type}')
        bucket_tags.append(f'client_type:{cli_type}')
        if radio_band:
            bucket_tags.append(f'radio_band:{radio_band}')
        if essid:
            bucket_tags.append(f'ssid:{essid}')
        if network:
            bucket_tags.append(f'network:{network}')
        self.gauge('client.count', count, tags=bucket_tags)

    def _collect_site_clients(
        self,
        client: UnifiClient,
        site_id: str,
        site_ref: str,
        site_tags: list[str],
        *,
        namespace: str,
        device_info_by_id: dict[str, DeviceIdentity],
        site_gateway_info: DeviceIdentity | None,
        stat_sta_by_mac: dict[str, dict[str, Any]],
        stat_sta_available: bool,
        now_ts: float,
    ) -> bool:
        try:
            clients = list(client.iter_clients(site_id))
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to collect clients for site %s: %s', site_ref, e)
            return False

        client_counts: Counter[str] = Counter()
        grouped_counts: Counter[ClientCountBucket] = Counter()
        seen_roam_keys: set[tuple[str, str]] = set()
        base_client_tags = [*site_tags, f'site_id:{site_id}', f'device_namespace:{namespace}']
        collect_client_metrics = bool(self.config.collect_client_metrics)
        for cli in clients:
            raw_type = cli.get('type')
            cli_type = raw_type.strip().lower() if isinstance(raw_type, str) and raw_type.strip() else 'unknown'
            client_counts[cli_type] += 1

            uplink_id = cli.get('uplinkDeviceId')
            dev_info: DeviceIdentity | None = device_info_by_id.get(uplink_id) if isinstance(uplink_id, str) else None
            if dev_info is None and cli_type in GATEWAY_FALLBACK_CLIENT_TYPES:
                dev_info = site_gateway_info

            dev_serial = dev_info[0] if dev_info is not None else None
            dev_name = dev_info[1] if dev_info is not None else None
            dev_type = dev_info[2] if dev_info is not None else None

            raw_mac = cli.get('macAddress')
            mac_key = normalize_mac_serial(raw_mac)
            sta = stat_sta_by_mac.get(mac_key) if mac_key else None

            essid = _sanitize_tag_value(sta.get('essid')) if sta is not None else None
            network = _sanitize_tag_value(sta.get('network')) if sta is not None else None
            radio_band = normalize_stat_radio_band(sta.get('radio')) if sta is not None else None

            grouped_counts[(dev_serial, dev_name, dev_type, cli_type, radio_band, essid, network)] += 1

            if not collect_client_metrics:
                continue

            client_tags = [*base_client_tags]
            if dev_serial:
                client_tags.append(f'device_id:{dev_serial}')
            if dev_name:
                client_tags.append(f'device_name:{dev_name}')
            if dev_type:
                client_tags.append(f'device_type:{dev_type}')

            raw_id = cli.get('id')
            if isinstance(raw_id, str) and raw_id.strip():
                client_tags.append(f'client_id:{raw_id.strip()}')

            if isinstance(raw_mac, str) and raw_mac.strip():
                client_tags.append(f'client_mac:{raw_mac.strip().lower()}')

            sanitized_name = _sanitize_tag_value(cli.get('name'))
            if sanitized_name:
                client_tags.append(f'client_name:{sanitized_name}')

            client_tags.append(f'client_type:{cli_type}')

            access = cli.get('access')
            if isinstance(access, dict):
                raw_access_type = access.get('type')
                if isinstance(raw_access_type, str) and raw_access_type.strip():
                    client_tags.append(f'client_access:{raw_access_type.strip().lower()}')

            if sta is not None:
                sw_port = sta.get('sw_port')
                if isinstance(sw_port, int) and not isinstance(sw_port, bool) and sw_port > 0:
                    client_tags.append(f'uplink_port:{sw_port}')
                elif isinstance(sw_port, str) and sw_port.strip():
                    client_tags.append(f'uplink_port:{sw_port.strip()}')

                if essid:
                    client_tags.append(f'ssid:{essid}')
                if network:
                    client_tags.append(f'network:{network}')
                if radio_band:
                    client_tags.append(f'radio_band:{radio_band}')

            self.gauge('client.connected', 1, tags=client_tags)
            connected_ts = _parse_iso_timestamp(cli.get('connectedAt'))
            if connected_ts is not None:
                self.gauge('client.connection_duration', max(0.0, now_ts - connected_ts), tags=client_tags)

            if sta is not None:
                client_key = mac_key or (raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else None)
                self._submit_client_stat_metrics(
                    sta,
                    cli_type,
                    client_tags,
                    site_id=site_id,
                    client_key=client_key,
                    seen_roam_keys=seen_roam_keys,
                )

        # Zero out recently seen buckets that emptied; forget buckets unseen for CLIENT_STATE_TTL
        # after emitting at least one transition zero. When /stat/sta is unavailable, preserve active
        # enriched buckets while Official /clients still shows clients on the same (device, client_type)
        # prefix and suppress overlapping unenriched fallback series until CLIENT_STATE_TTL elapses.
        now = time.monotonic()
        seen_buckets = self._seen_client_count_buckets.setdefault(site_id, {})
        official_prefix_counts: Counter[ClientCountPrefix] = Counter()
        for bucket, count in grouped_counts.items():
            official_prefix_counts[bucket[:4]] += count

        active_enriched_prefixes: set[ClientCountPrefix] = set()
        if not stat_sta_available:
            for bucket, (last_seen, zero_emitted) in list(seen_buckets.items()):
                if not _is_enriched_client_bucket(bucket):
                    continue
                if official_prefix_counts[bucket[:4]] > 0:
                    if now - last_seen >= CLIENT_STATE_TTL:
                        del seen_buckets[bucket]
                    elif not zero_emitted:
                        active_enriched_prefixes.add(bucket[:4])

        for bucket, count in grouped_counts.items():
            if (
                not stat_sta_available
                and not _is_enriched_client_bucket(bucket)
                and bucket[:4] in active_enriched_prefixes
            ):
                continue
            seen_buckets[bucket] = (now, False)
            self._emit_client_count(bucket, count, base_client_tags)

        for bucket, (last_seen, zero_emitted) in list(seen_buckets.items()):
            if bucket in grouped_counts:
                continue
            if not stat_sta_available and _is_enriched_client_bucket(bucket) and official_prefix_counts[bucket[:4]] > 0:
                continue
            expired = now - last_seen >= CLIENT_STATE_TTL
            if not zero_emitted:
                self._emit_client_count(bucket, 0, base_client_tags)
                if expired:
                    del seen_buckets[bucket]
                else:
                    seen_buckets[bucket] = (last_seen, True)
            elif expired:
                del seen_buckets[bucket]
            else:
                self._emit_client_count(bucket, 0, base_client_tags)

        seen_types = self._seen_site_client_types.setdefault(site_id, set())
        for cli_type in seen_types | set(client_counts.keys()):
            self.gauge('site.clients', client_counts.get(cli_type, 0), tags=[*site_tags, f'client_type:{cli_type}'])
        seen_types.update(client_counts.keys())

        if collect_client_metrics and stat_sta_available:
            self._prune_site_roam_counts(site_id, seen_roam_keys)
            return True
        return False

    def _prune_site_roam_counts(self, site_id: str, seen_roam_keys: set[tuple[str, str]]) -> None:
        for roam_key in list(self._last_client_roam_counts):
            if roam_key[0] != site_id or roam_key in seen_roam_keys:
                continue
            prev_roam, missed_polls = self._last_client_roam_counts[roam_key]
            next_missed = missed_polls + 1
            if next_missed > ROAM_STATE_GRACE_POLLS:
                del self._last_client_roam_counts[roam_key]
            else:
                self._last_client_roam_counts[roam_key] = (prev_roam, next_missed)

    def _enforce_roam_state_cap(self, polled_sites: set[str]) -> None:
        if len(self._last_client_roam_counts) <= MAX_ROAM_STATE_ENTRIES:
            return
        # Prefer evicting inactive entries from sites that completed a sweep this cycle first,
        # preserving baselines on sites whose poll failed this cycle when possible.
        for roam_key in list(self._last_client_roam_counts):
            if len(self._last_client_roam_counts) <= MAX_ROAM_STATE_ENTRIES:
                return
            if roam_key[0] in polled_sites and self._last_client_roam_counts[roam_key][1] > 0:
                del self._last_client_roam_counts[roam_key]
        for roam_key in list(self._last_client_roam_counts):
            if len(self._last_client_roam_counts) <= MAX_ROAM_STATE_ENTRIES:
                return
            if self._last_client_roam_counts[roam_key][1] > 0:
                del self._last_client_roam_counts[roam_key]

    def _submit_client_stat_metrics(
        self,
        sta: dict[str, Any],
        cli_type: str,
        client_tags: list[str],
        *,
        site_id: str,
        client_key: str | None,
        seen_roam_keys: set[tuple[str, str]] | None = None,
    ) -> None:
        # Wireless signal quality and PHY rates (UniFi reports tx_rate/rx_rate in kbps -> bit/s).
        # client.rx_rate and client.tx_rate remain raw AP-radio PHY link rates as reported by /stat/sta.
        signal = _coerce_float(sta.get('signal'))
        if signal is not None:
            self.gauge('client.signal', signal, tags=client_tags)

        snr = _coerce_float(sta.get('rssi'))
        if snr is not None:
            self.gauge('client.snr', snr, tags=client_tags)

        tx_rate_kbps = _coerce_float(sta.get('tx_rate'))
        if tx_rate_kbps is not None:
            self.gauge('client.tx_rate', tx_rate_kbps * 1000.0, tags=client_tags)

        rx_rate_kbps = _coerce_float(sta.get('rx_rate'))
        if rx_rate_kbps is not None:
            self.gauge('client.rx_rate', rx_rate_kbps * 1000.0, tags=client_tags)

        # Experience score (guard UniFi -1 sentinel).
        satisfaction = _coerce_float(sta.get('satisfaction'))
        if satisfaction is not None and satisfaction >= 0:
            self.gauge('client.satisfaction', satisfaction, tags=client_tags)

        # Unified throughput across wired (wired-* with fallback) and wireless clients.
        # UniFi /stat/sta reports byte counters and rates from the AP/switch perspective
        # (tx = AP/switch -> client = client download; rx = client -> AP/switch = client upload,
        # matching the UniFi Web UI Down/Up columns). Normalize to the client's perspective so
        # client.*.rx represents download (received by client) and client.*.tx represents upload
        # (transmitted by client).
        raw_is_wired = sta.get('is_wired')
        is_wired = raw_is_wired if isinstance(raw_is_wired, bool) else cli_type == 'wired'
        if is_wired:
            client_rx_bytes = _coerce_float(sta.get('wired-tx_bytes'))
            if client_rx_bytes is None:
                client_rx_bytes = _coerce_float(sta.get('tx_bytes'))
            client_tx_bytes = _coerce_float(sta.get('wired-rx_bytes'))
            if client_tx_bytes is None:
                client_tx_bytes = _coerce_float(sta.get('rx_bytes'))
            client_rx_bytes_r = _coerce_float(sta.get('wired-tx_bytes-r'))
            if client_rx_bytes_r is None:
                client_rx_bytes_r = _coerce_float(sta.get('tx_bytes-r'))
            client_tx_bytes_r = _coerce_float(sta.get('wired-rx_bytes-r'))
            if client_tx_bytes_r is None:
                client_tx_bytes_r = _coerce_float(sta.get('rx_bytes-r'))
        else:
            client_rx_bytes = _coerce_float(sta.get('tx_bytes'))
            client_tx_bytes = _coerce_float(sta.get('rx_bytes'))
            client_rx_bytes_r = _coerce_float(sta.get('tx_bytes-r'))
            client_tx_bytes_r = _coerce_float(sta.get('rx_bytes-r'))

        if client_rx_bytes is not None and client_rx_bytes >= 0:
            self.monotonic_count('client.bytes.rx', client_rx_bytes, tags=client_tags)
        if client_tx_bytes is not None and client_tx_bytes >= 0:
            self.monotonic_count('client.bytes.tx', client_tx_bytes, tags=client_tags)
        if client_rx_bytes_r is not None:
            self.gauge('client.bandwidth.rx.rate', client_rx_bytes_r * 8.0, tags=client_tags)
        if client_tx_bytes_r is not None:
            self.gauge('client.bandwidth.tx.rate', client_tx_bytes_r * 8.0, tags=client_tags)

        roam_count = _coerce_float(sta.get('roam_count'))
        if roam_count is not None and roam_count >= 0:
            resolved_client_key = client_key or normalize_mac_serial(sta.get('mac'))
            if resolved_client_key:
                roam_state_key = (site_id, resolved_client_key)
                prev_state = self._last_client_roam_counts.get(roam_state_key)
                prev_roam = prev_state[0] if prev_state is not None else None
                self._last_client_roam_counts[roam_state_key] = (roam_count, 0)
                self._last_client_roam_counts.move_to_end(roam_state_key)
                if seen_roam_keys is not None:
                    seen_roam_keys.add(roam_state_key)
                if prev_roam is None or roam_count < prev_roam:
                    delta = 0.0
                else:
                    delta = roam_count - prev_roam
                self.count('client.roam.count', delta, tags=client_tags)

    def _collect_site_vpn_tunnels(self, client: UnifiClient, site_id: str, site_ref: str, site_tags: list[str]) -> None:
        try:
            tunnel_counts: Counter[str] = Counter()
            for tunnel in client.iter_vpn_tunnels(site_id):
                vpn_type = str(tunnel.get('type') or 'unknown').lower()
                tunnel_counts[vpn_type] += 1
        except HTTPClientStatusError as e:
            if e.response is not None and e.response.status_code in OPTIONAL_ENDPOINT_STATUS_CODES:
                self.log.debug(
                    'Endpoint for site-to-site VPN tunnels on site %s returned HTTP %s; skipping site.vpn.tunnels',
                    site_ref,
                    e.response.status_code,
                )
                return
            self.warning('Failed to collect site-to-site VPN tunnels for site %s: %s', site_ref, e)
            return
        except (HTTPClientError, ValueError) as e:
            self.warning('Failed to collect site-to-site VPN tunnels for site %s: %s', site_ref, e)
            return

        seen_vpn_types = self._seen_site_vpn_types.setdefault(site_id, set())
        seen_vpn_types.update(tunnel_counts.keys())
        for vpn_type in sorted(seen_vpn_types):
            self.gauge('site.vpn.tunnels', tunnel_counts.get(vpn_type, 0), tags=[*site_tags, f'vpn_type:{vpn_type}'])

    def _collect_site_inventory_counts(
        self,
        client: UnifiClient,
        site_id: str,
        site_ref: str,
        site_tags: list[str],
    ) -> None:
        for label, iterator_fn, metric in (
            ('WANs', client.iter_wans, 'site.wans'),
            ('networks', client.iter_networks, 'site.networks'),
            ('Wi-Fi broadcasts', client.iter_wifi_broadcasts, 'site.wifi_broadcasts'),
        ):
            try:
                count = sum(1 for _ in iterator_fn(site_id))
                self.gauge(metric, count, tags=site_tags)
            except HTTPClientStatusError as e:
                if e.response is not None and e.response.status_code in OPTIONAL_ENDPOINT_STATUS_CODES:
                    self.log.debug(
                        'Endpoint for %s on site %s returned HTTP %s; omitting %s',
                        label,
                        site_ref,
                        e.response.status_code,
                        metric,
                    )
                    continue
                self.warning('Failed to collect %s for site %s: %s', label, site_ref, e)
            except (HTTPClientError, ValueError) as e:
                self.warning('Failed to collect %s for site %s: %s', label, site_ref, e)

    def _submit_stat_health_and_wan_metrics(
        self,
        stat_devices: list[dict[str, Any]],
        stat_health: list[dict[str, Any]],
        site_tags: list[str],
        *,
        namespace: str,
        device_info_by_serial: dict[str, DeviceIdentity],
        site_gateway_info: DeviceIdentity | None,
    ) -> None:
        health_by_subsystem: dict[str, dict[str, Any]] = {}
        for entry in stat_health:
            sub = str(entry.get('subsystem') or '').strip().lower()
            if not sub:
                continue
            health_by_subsystem[sub] = entry
            status_str = str(entry.get('status') or 'unknown').strip().lower()
            sub_tags = [*site_tags, f'subsystem:{sub}']

            self.gauge(
                'site.subsystem.status',
                1 if status_str == 'ok' else 0,
                tags=[*sub_tags, f'subsystem_status:{status_str}'],
            )

            rx_bytes_r = _coerce_float(entry.get('rx_bytes-r'))
            if rx_bytes_r is not None:
                self.gauge('site.subsystem.bandwidth.rx.rate', rx_bytes_r * 8.0, tags=sub_tags)
            tx_bytes_r = _coerce_float(entry.get('tx_bytes-r'))
            if tx_bytes_r is not None:
                self.gauge('site.subsystem.bandwidth.tx.rate', tx_bytes_r * 8.0, tags=sub_tags)

            for field, metric in (
                ('num_user', 'site.subsystem.users'),
                ('num_guest', 'site.subsystem.guests'),
                ('num_iot', 'site.subsystem.iot'),
            ):
                val = _coerce_float(entry.get(field))
                if val is not None:
                    self.gauge(metric, val, tags=sub_tags)

        # Remote user VPN metrics from /stat/health vpn subsystem.
        vpn_entry = health_by_subsystem.get('vpn')
        if isinstance(vpn_entry, dict):
            active = _coerce_float(vpn_entry.get('remote_user_num_active'))
            if active is not None:
                self.gauge('vpn.remote_users.active', active, tags=site_tags)
            rx_bytes = _coerce_float(vpn_entry.get('remote_user_rx_bytes'))
            if rx_bytes is not None and rx_bytes >= 0:
                self.monotonic_count('vpn.remote_users.rx.bytes', rx_bytes, tags=site_tags)
            tx_bytes = _coerce_float(vpn_entry.get('remote_user_tx_bytes'))
            if tx_bytes is not None and tx_bytes >= 0:
                self.monotonic_count('vpn.remote_users.tx.bytes', tx_bytes, tags=site_tags)

        # WAN metrics from gateway wan1/wan2 in /stat/device (enriched with /stat/health wan/www).
        wan_health = health_by_subsystem.get('wan', {})
        www_health = health_by_subsystem.get('www', {})
        raw_isp = wan_health.get('isp_name')
        isp_name = raw_isp.strip() if isinstance(raw_isp, str) and raw_isp.strip() else None
        health_uptime_stats = _as_dict(wan_health.get('uptime_stats'))

        emitted_wan_from_gateway = False
        gw_mac = _extract_health_gw_mac(stat_health)
        gateway_speedtest, speedtest_dev = _select_gateway_speedtest(stat_devices, gw_mac)

        def _resolve_stat_dev_identity(stat_dev: dict[str, Any] | None) -> DeviceIdentity | None:
            if stat_dev is not None:
                mac_key = normalize_mac_serial(stat_dev.get('mac'))
                if mac_key and mac_key in device_info_by_serial:
                    return device_info_by_serial[mac_key]
                device_key = mac_key or resolve_device_key(stat_dev)
                if device_key and device_key.upper() in device_info_by_serial:
                    return device_info_by_serial[device_key.upper()]
                if device_key:
                    return (device_key, _sanitize_tag_value(stat_dev.get('name')), 'router')
            return site_gateway_info

        for dev in stat_devices:
            if not isinstance(dev.get('wan1'), dict) and not isinstance(dev.get('wan2'), dict):
                continue
            dev_uptime_stats = _as_dict(dev.get('uptime_stats'))
            gw_tags = _device_identity_tags(namespace, _resolve_stat_dev_identity(dev))

            for wan_key, uptime_key in (('wan1', 'WAN'), ('wan2', 'WAN2')):
                wan = dev.get(wan_key)
                if not isinstance(wan, dict):
                    continue
                emitted_wan_from_gateway = True
                wan_ifname = str(wan.get('ifname') or wan.get('name') or wan_key)
                wan_tags = [*site_tags, *gw_tags, f'wan_interface:{wan_key}', f'interface:{wan_ifname}']
                if wan_key == 'wan1' and isp_name:
                    wan_tags.append(f'isp_name:{isp_name}')

                up = wan.get('up')
                if isinstance(up, bool):
                    self.gauge('wan.status', 1 if up else 0, tags=wan_tags)

                rx_bytes_r = _coerce_float(wan.get('rx_bytes-r'))
                if rx_bytes_r is not None:
                    self.gauge('wan.bandwidth.rx.rate', rx_bytes_r * 8.0, tags=wan_tags)
                tx_bytes_r = _coerce_float(wan.get('tx_bytes-r'))
                if tx_bytes_r is not None:
                    self.gauge('wan.bandwidth.tx.rate', tx_bytes_r * 8.0, tags=wan_tags)

                u_stats = dev_uptime_stats.get(uptime_key)
                if not isinstance(u_stats, dict):
                    u_stats = health_uptime_stats.get(uptime_key)
                if not isinstance(u_stats, dict):
                    u_stats = {}

                latency = _coerce_float(wan.get('latency'))
                if latency is None:
                    latency = _coerce_float(u_stats.get('latency_average'))
                if latency is not None:
                    self.gauge('wan.latency', latency, tags=wan_tags)

                availability = _coerce_float(wan.get('availability'))
                if availability is None:
                    availability = _coerce_float(u_stats.get('availability'))
                if availability is not None:
                    self.gauge('wan.availability', availability, tags=wan_tags)

                self._submit_wan_monitor_metrics(u_stats, wan_tags)

        # Fallback WAN metrics from /stat/health when no gateway device provided wan1/wan2.
        if not emitted_wan_from_gateway and wan_health:
            health_gw_info = device_info_by_serial.get(gw_mac) if gw_mac else None
            if health_gw_info is None:
                health_gw_info = site_gateway_info
            wan_tags = [*site_tags, *_device_identity_tags(namespace, health_gw_info), 'wan_interface:wan1']
            if isp_name:
                wan_tags.append(f'isp_name:{isp_name}')
            wan_status = str(wan_health.get('status') or '').lower()
            self.gauge('wan.status', 1 if wan_status == 'ok' else 0, tags=wan_tags)
            rx_bytes_r = _coerce_float(wan_health.get('rx_bytes-r'))
            if rx_bytes_r is not None:
                self.gauge('wan.bandwidth.rx.rate', rx_bytes_r * 8.0, tags=wan_tags)
            tx_bytes_r = _coerce_float(wan_health.get('tx_bytes-r'))
            if tx_bytes_r is not None:
                self.gauge('wan.bandwidth.tx.rate', tx_bytes_r * 8.0, tags=wan_tags)
            www_latency = _coerce_float(www_health.get('latency'))
            if www_latency is not None:
                self.gauge('wan.latency', www_latency, tags=wan_tags)
            primary_uptime = health_uptime_stats.get('WAN')
            if isinstance(primary_uptime, dict):
                avail = _coerce_float(primary_uptime.get('availability'))
                if avail is not None:
                    self.gauge('wan.availability', avail, tags=wan_tags)
                self._submit_wan_monitor_metrics(primary_uptime, wan_tags)

        # WAN speedtest metrics from /stat/health www (fallback gateway speedtest-status).
        st_gw_info = _resolve_stat_dev_identity(speedtest_dev)
        st_tags = [*site_tags, *_device_identity_tags(namespace, st_gw_info)]
        if isp_name:
            st_tags.append(f'isp_name:{isp_name}')
        if isinstance(gateway_speedtest, dict):
            server = gateway_speedtest.get('server')
            if isinstance(server, dict):
                provider = _sanitize_tag_value(server.get('provider'))
                if provider:
                    st_tags.append(f'speedtest_server_provider:{provider}')
                city = _sanitize_tag_value(server.get('city'))
                if city:
                    st_tags.append(f'speedtest_server_city:{city}')
                country = _sanitize_tag_value(server.get('cc')) or _sanitize_tag_value(server.get('country'))
                if country:
                    st_tags.append(f'speedtest_server_country:{country}')

        xput_down = _coerce_float(www_health.get('xput_down'))
        if xput_down is None and isinstance(gateway_speedtest, dict):
            xput_down = _coerce_float(gateway_speedtest.get('xput_download'))

        xput_up = _coerce_float(www_health.get('xput_up'))
        if xput_up is None and isinstance(gateway_speedtest, dict):
            xput_up = _coerce_float(gateway_speedtest.get('xput_upload'))

        st_ping = _coerce_float(www_health.get('speedtest_ping'))
        if st_ping is None and isinstance(gateway_speedtest, dict):
            st_ping = _coerce_float(gateway_speedtest.get('latency'))

        raw_st_status = str(www_health.get('speedtest_status') or '').strip().lower()
        gw_status_summary = gateway_speedtest.get('status_summary') if isinstance(gateway_speedtest, dict) else None
        is_error = (raw_st_status == 'error') or (
            not raw_st_status and not isinstance(gw_status_summary, bool) and gw_status_summary == 3
        )
        is_running = raw_st_status == 'running'
        has_real_measurement = any(v is not None and v > 0 for v in (xput_down, xput_up, st_ping))

        if is_error:
            self.gauge('wan.speedtest.status', 0, tags=st_tags)
        elif is_running:
            pass
        elif has_real_measurement:
            self.gauge('wan.speedtest.status', 1, tags=st_tags)
            if xput_down is not None and xput_down > 0:
                self.gauge('wan.speedtest.download', xput_down, tags=st_tags)
            if xput_up is not None and xput_up > 0:
                self.gauge('wan.speedtest.upload', xput_up, tags=st_tags)
            if st_ping is not None and st_ping >= 0:
                self.gauge('wan.speedtest.latency', st_ping, tags=st_tags)

    def _submit_wan_monitor_metrics(self, u_stats: dict[str, Any], wan_tags: list[str]) -> None:
        seen: set[tuple[str, str]] = set()
        for field in ('monitors', 'alerting_monitors'):
            raw_monitors = u_stats.get(field)
            if not isinstance(raw_monitors, list):
                continue
            for monitor in raw_monitors:
                if not isinstance(monitor, dict):
                    continue
                target = _sanitize_tag_value(monitor.get('target'))
                raw_type = _sanitize_tag_value(monitor.get('type'))
                mon_type = raw_type.lower() if raw_type else None
                if not target or not mon_type:
                    continue
                key = (target, mon_type)
                if key in seen:
                    continue
                seen.add(key)

                mon_tags = [*wan_tags, f'monitor_target:{target}', f'monitor_type:{mon_type}']
                availability = _coerce_float(monitor.get('availability'))
                if availability is not None:
                    self.gauge('wan.monitor.availability', availability, tags=mon_tags)
                latency = _coerce_float(monitor.get('latency_average'))
                if latency is not None:
                    self.gauge('wan.monitor.latency', latency, tags=mon_tags)
