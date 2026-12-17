# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .constants import (
    ADMIN_STATUS_DOWN,
    ADMIN_STATUS_UP,
    GATEWAY_EXACT_MODELS,
    GATEWAY_MODEL_PREFIXES,
    INTEGRATION,
    OPER_STATUS_DOWN,
    OPER_STATUS_UNKNOWN,
    OPER_STATUS_UP,
    OS_NAME,
    PAYLOAD_METADATA_BATCH_SIZE,
    PORT_OPER_STATUS_MAP,
    RADIO_BAND_MAP,
    RADIO_INTERFACE_INDEX_FALLBACK_START,
    RADIO_INTERFACE_INDEX_MAP,
    STATUS_REACHABLE,
    STATUS_UNREACHABLE,
    TOPOLOGY_SOURCE_TYPE_LLDP,
    VENDOR,
)


class DeviceMetadata(BaseModel):
    integration: str = INTEGRATION
    id: str
    id_tags: list[str]
    tags: list[str]
    ip_address: str
    status: int
    name: str
    vendor: str = VENDOR
    serial_number: str
    location: str
    version: str
    product_name: str
    model: str
    os_name: str = OS_NAME
    device_type: str
    site_id: str
    site_name: str
    namespace: str


class InterfaceMetadata(BaseModel):
    integration: str = INTEGRATION
    device_id: str
    raw_id: str
    raw_id_type: str = 'port_idx'
    id_tags: list[str]
    name: str
    alias: str | None = None
    description: str | None = None
    mac_address: str | None = None
    index: int | None = None
    admin_status: int | None = None
    oper_status: int
    speed: int | None = None
    is_physical: bool = True


class TopologyLinkDevice(BaseModel):
    dd_id: str | None = None
    id: str | None = None
    id_type: str | None = None
    name: str | None = None
    ip_address: str | None = None


class TopologyLinkInterface(BaseModel):
    dd_id: str | None = None
    id: str | None = None
    id_type: str | None = None
    description: str | None = None


class TopologyLinkSide(BaseModel):
    device: TopologyLinkDevice | None = None
    interface: TopologyLinkInterface | None = None


class TopologyLinkMetadata(BaseModel):
    id: str
    source_type: str = TOPOLOGY_SOURCE_TYPE_LLDP
    local: TopologyLinkSide
    remote: TopologyLinkSide
    integration: str = INTEGRATION


MetadataItem = DeviceMetadata | InterfaceMetadata | TopologyLinkMetadata


class NetworkDevicesMetadata(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    integration: str = INTEGRATION
    namespace: str
    devices: list[DeviceMetadata] = Field(default_factory=list)
    interfaces: list[InterfaceMetadata] = Field(default_factory=list)
    links: list[TopologyLinkMetadata] = Field(default_factory=list)
    collect_timestamp: int | None = None
    size: int = Field(default=0, exclude=True)

    def append(self, item: MetadataItem) -> None:
        if isinstance(item, DeviceMetadata):
            self.devices.append(item)
        elif isinstance(item, InterfaceMetadata):
            self.interfaces.append(item)
        elif isinstance(item, TopologyLinkMetadata):
            self.links.append(item)
        self.size += 1


def normalize_mac_serial(mac: Any) -> str | None:
    """Strip separators from a MAC address and return uppercase hex, or None."""
    if isinstance(mac, str) and mac.strip():
        cleaned = mac.replace(':', '').replace('-', '').strip().upper()
        if cleaned:
            return cleaned
    return None


def _clean_mac(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    return None


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def format_frequency_band(freq: Any) -> str:
    if isinstance(freq, float) and freq.is_integer():
        return f'{int(freq)}ghz'
    return f'{freq}ghz'


def normalize_stat_radio_band(radio: Any) -> str | None:
    if not isinstance(radio, str) or not radio.strip():
        return None
    key = radio.strip().lower()
    return RADIO_BAND_MAP.get(key, key)


def resolve_device_serial(device: dict[str, Any]) -> str | None:
    """Return the device serial number, falling back to colon/hyphen-stripped uppercase MAC, or None."""
    serial = device.get('serial')
    if isinstance(serial, str) and serial.strip():
        return serial.strip()
    return normalize_mac_serial(device.get('macAddress') or device.get('mac'))


def extract_device_features(device: dict[str, Any]) -> list[str]:
    """Return sorted feature names declared on a UniFi device."""
    raw_features = device.get('features')
    if isinstance(raw_features, dict):
        return sorted(str(f) for f in raw_features.keys() if str(f))
    if isinstance(raw_features, list):
        return sorted({str(f) for f in raw_features if str(f)})
    return []


def resolve_device_type(device: dict[str, Any]) -> str:
    """Map UniFi device features and model to a supported Datadog NDM device_type."""
    feature_names = set(extract_device_features(device))

    if 'gateway' in feature_names:
        return 'router'

    model = str(device.get('model') or '').strip().upper()
    if model in GATEWAY_EXACT_MODELS or model.startswith(GATEWAY_MODEL_PREFIXES):
        return 'router'

    if 'accessPoint' in feature_names:
        return 'access_point'
    if 'switching' in feature_names:
        return 'switch'
    return 'other'


def create_device_metadata(
    device: dict[str, Any],
    *,
    site_id: str,
    site_ref: str,
    site_name: str,
    namespace: str,
    base_tags: list[str],
    console_host: str = '',
    network_version: str | None = None,
    device_tags: list[str] | None = None,
) -> DeviceMetadata:
    serial = resolve_device_serial(device)
    if serial is None:
        raise ValueError('Cannot build DeviceMetadata without serial or macAddress')
    ip_address = str(device.get('ipAddress') or '')
    name = str(device.get('name') or serial)
    model = str(device.get('model') or '')
    version = str(device.get('firmwareVersion') or '')
    device_type = resolve_device_type(device)
    state_lower = str(device.get('state') or 'unknown').lower()
    is_online = state_lower == 'online'
    mac_lower = _clean_mac(device.get('macAddress') or device.get('mac'))

    tags = [
        *base_tags,
        f'device_namespace:{namespace}',
        f'device_id:{serial}',
        f'device_hostname:{name}',
        f'device_vendor:{VENDOR}',
        f'source:{INTEGRATION}',
        f'integration:{INTEGRATION}',
        f'device_serial:{serial}',
        f'device_state:{state_lower}',
        f'os_name:{OS_NAME}',
        f'site:{site_ref}',
        f'site_id:{site_id}',
        f'site_ref:{site_ref}',
        f'site_name:{site_name}',
        f'device_type:{device_type}',
    ]
    if ip_address:
        tags.append(f'device_ip:{ip_address}')
    if model:
        tags.append(f'device_model:{model}')
    if mac_lower:
        tags.append(f'device_mac:{mac_lower}')
    if version:
        tags.append(f'firmware_version:{version}')
    updatable = device.get('firmwareUpdatable')
    if isinstance(updatable, bool):
        tags.append(f'firmware_updatable:{str(updatable).lower()}')
    supported = device.get('supported')
    if isinstance(supported, bool):
        tags.append(f'supported:{str(supported).lower()}')
    for feature in extract_device_features(device):
        tags.append(f'device_feature:{feature}')
    if console_host:
        tags.append(f'unifi_console:{console_host}')
    if network_version:
        tags.append(f'unifi_network_version:{network_version}')
    if device_tags:
        for tag_name in device_tags:
            stripped = tag_name.strip()
            if stripped:
                tags.append(f'unifi_device_tag:{stripped}')

    deduped_tags = list(dict.fromkeys(tags))

    return DeviceMetadata(
        id=serial,
        id_tags=[f'device_namespace:{namespace}', f'device_id:{serial}'],
        tags=deduped_tags,
        ip_address=ip_address,
        status=STATUS_REACHABLE if is_online else STATUS_UNREACHABLE,
        name=name,
        serial_number=serial,
        location=site_name,
        version=version,
        product_name=model,
        model=model,
        device_type=device_type,
        site_id=site_id,
        site_name=site_name,
        namespace=namespace,
    )


def create_interface_metadata(
    device_serial: str,
    port: dict[str, Any],
    *,
    stat_port: dict[str, Any] | None = None,
) -> InterfaceMetadata | None:
    idx = port.get('idx')
    if not _is_positive_int(idx):
        return None
    assert isinstance(idx, int)
    default_name = f'Port {idx}'

    custom_name: str | None = None
    admin_status: int | None = None
    mac_address: str | None = None
    if isinstance(stat_port, dict):
        raw_name = stat_port.get('name')
        if isinstance(raw_name, str) and raw_name.strip():
            custom_name = raw_name.strip()
        enable = stat_port.get('enable')
        if isinstance(enable, bool):
            admin_status = ADMIN_STATUS_UP if enable else ADMIN_STATUS_DOWN
        mac_address = _clean_mac(stat_port.get('mac'))

    name = custom_name or default_name
    alias = custom_name if custom_name and custom_name != default_name else None

    state = str(port.get('state') or '').upper()
    oper_status = PORT_OPER_STATUS_MAP.get(state, OPER_STATUS_UNKNOWN)
    if oper_status == OPER_STATUS_UNKNOWN and isinstance(stat_port, dict) and isinstance(stat_port.get('up'), bool):
        oper_status = OPER_STATUS_UP if stat_port['up'] else OPER_STATUS_DOWN

    speed_mbps = port.get('speedMbps')
    if not (isinstance(speed_mbps, (int, float)) and not isinstance(speed_mbps, bool) and speed_mbps > 0):
        stat_speed = stat_port.get('speed') if isinstance(stat_port, dict) else None
        speed_mbps = (
            stat_speed
            if isinstance(stat_speed, (int, float)) and not isinstance(stat_speed, bool) and stat_speed > 0
            else None
        )
    speed_bps = int(speed_mbps) * 1_000_000 if speed_mbps is not None else None

    return InterfaceMetadata(
        device_id=device_serial,
        raw_id=str(idx),
        id_tags=[f'interface:{default_name}'],
        name=name,
        alias=alias,
        mac_address=mac_address,
        index=idx,
        admin_status=admin_status,
        oper_status=oper_status,
        speed=speed_bps,
        is_physical=True,
    )


def create_ap_uplink_interface_metadata(
    device_serial: str,
    stat_device: dict[str, Any],
    *,
    device_mac: str | None = None,
) -> InterfaceMetadata | None:
    """Create physical Ethernet uplink InterfaceMetadata for an AP from /stat/device uplink."""
    uplink = stat_device.get('uplink')
    if not isinstance(uplink, dict):
        return None
    idx = uplink.get('port_idx')
    if not _is_positive_int(idx):
        return None
    assert isinstance(idx, int)

    default_name = f'Port {idx}'
    raw_name = uplink.get('name')
    uplink_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
    name = uplink_name or default_name
    alias = uplink_name if uplink_name and uplink_name != default_name else None

    mac_address = _clean_mac(uplink.get('mac') or device_mac or stat_device.get('mac'))
    up = uplink.get('up')
    if isinstance(up, bool):
        oper_status = OPER_STATUS_UP if up else OPER_STATUS_DOWN
    else:
        oper_status = OPER_STATUS_UNKNOWN

    speed_mbps = uplink.get('speed')
    speed_bps = (
        int(speed_mbps) * 1_000_000
        if isinstance(speed_mbps, (int, float)) and not isinstance(speed_mbps, bool) and speed_mbps > 0
        else None
    )

    return InterfaceMetadata(
        device_id=device_serial,
        raw_id=str(idx),
        id_tags=[f'interface:{default_name}'],
        name=name,
        alias=alias,
        mac_address=mac_address,
        index=idx,
        admin_status=ADMIN_STATUS_UP,
        oper_status=oper_status,
        speed=speed_bps,
        is_physical=True,
    )


@dataclass(frozen=True)
class PairedRadio:
    """Normalized radio entry pairing Official API and /stat/device data without collapsing same-band radios."""

    band: str
    ordinal: int
    same_band_count: int
    radio_name: str
    detail: dict[str, Any]
    stat: dict[str, Any]
    rtable: dict[str, Any]
    rstat: dict[str, Any]
    vap_bssid: str | None


def _clean_radio_name(value: Any) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else ''


def _extract_radio_channel(entry: dict[str, Any]) -> int | None:
    raw = entry.get('channel')
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        channel = int(raw)
        return channel if channel > 0 else None
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.isdigit():
            channel = int(stripped)
            return channel if channel > 0 else None
    return None


def _unique_index_by_key[K](indexed_items: list[tuple[int, K | None]]) -> dict[K, int]:
    """Return key -> index only for keys that occur exactly once."""
    counts: dict[K, int] = {}
    first_idx: dict[K, int] = {}
    for idx, key in indexed_items:
        if key is None:
            continue
        counts[key] = counts.get(key, 0) + 1
        if key not in first_idx:
            first_idx[key] = idx
    return {key: first_idx[key] for key, cnt in counts.items() if cnt == 1}


def radio_identity_tags(radio: PairedRadio) -> list[str]:
    """Return stable radio identity tags shared by NDM InterfaceMetadata.id_tags and radio.* metrics.

    Single-radio-per-band APs use band-only identity so metrics and metadata remain stable when
    /stat/device is temporarily unavailable. Multi-radio same-band APs add radio_name (or radio_index
    when unnamed) to keep each same-band radio distinct.
    """
    tags = [f'radio_band:{radio.band}']
    if radio.same_band_count > 1:
        if radio.radio_name:
            tags.append(f'radio_name:{radio.radio_name}')
        else:
            tags.append(f'radio_index:{radio.ordinal}')
    return tags


def pair_device_radios(
    detail_radios: Any,
    stats_radios: Any = None,
    stat_device: dict[str, Any] | None = None,
) -> list[PairedRadio]:
    """Pair per-radio entries across Official API and /stat/device without positional cross-association."""
    detail_by_band: dict[str, list[dict[str, Any]]] = {}
    if isinstance(detail_radios, list):
        for radio in detail_radios:
            if isinstance(radio, dict) and radio.get('frequencyGHz') is not None:
                band = format_frequency_band(radio['frequencyGHz'])
                detail_by_band.setdefault(band, []).append(radio)

    stats_by_band: dict[str, list[dict[str, Any]]] = {}
    if isinstance(stats_radios, list):
        for radio in stats_radios:
            if isinstance(radio, dict) and radio.get('frequencyGHz') is not None:
                band = format_frequency_band(radio['frequencyGHz'])
                stats_by_band.setdefault(band, []).append(radio)

    stat_table_by_band: dict[str, list[dict[str, Any]]] = {}
    stat_stats_by_band: dict[str, list[dict[str, Any]]] = {}
    vap_bssid_by_name: dict[str, str] = {}
    vap_bssid_by_band: dict[str, str] = {}
    if isinstance(stat_device, dict):
        for entry in stat_device.get('radio_table') or ():
            if isinstance(entry, dict):
                stat_band = normalize_stat_radio_band(entry.get('radio'))
                if stat_band:
                    stat_table_by_band.setdefault(stat_band, []).append(entry)
        for entry in stat_device.get('radio_table_stats') or ():
            if isinstance(entry, dict):
                stat_band = normalize_stat_radio_band(entry.get('radio'))
                if stat_band:
                    stat_stats_by_band.setdefault(stat_band, []).append(entry)
        for vap in stat_device.get('vap_table') or ():
            if isinstance(vap, dict):
                bssid = _clean_mac(vap.get('bssid'))
                if not bssid:
                    continue
                vap_name = _clean_radio_name(vap.get('radio_name'))
                if vap_name and vap_name not in vap_bssid_by_name:
                    vap_bssid_by_name[vap_name] = bssid
                vap_band = normalize_stat_radio_band(vap.get('radio'))
                if vap_band and vap_band not in vap_bssid_by_band:
                    vap_bssid_by_band[vap_band] = bssid

    all_bands = sorted(set(detail_by_band) | set(stats_by_band) | set(stat_table_by_band) | set(stat_stats_by_band))
    paired: list[PairedRadio] = []

    for band in all_bands:
        d_list = detail_by_band.get(band, [])
        s_list = stats_by_band.get(band, [])
        tables = stat_table_by_band.get(band, [])
        rstats = stat_stats_by_band.get(band, [])

        # Fast path: at most one radio exists in this band across all sources.
        if max(len(d_list), len(s_list), len(tables), len(rstats)) == 1:
            detail = d_list[0] if d_list else {}
            stat = s_list[0] if s_list else {}
            rtable = tables[0] if tables else {}
            rstat = rstats[0] if rstats else {}
            radio_name = (
                _clean_radio_name(rtable.get('name'))
                or _clean_radio_name(rstat.get('name'))
                or _clean_radio_name(detail.get('name'))
                or _clean_radio_name(stat.get('name'))
            )
            vap_bssid = (vap_bssid_by_name.get(radio_name) if radio_name else None) or vap_bssid_by_band.get(band)
            paired.append(
                PairedRadio(
                    band=band,
                    ordinal=0,
                    same_band_count=1,
                    radio_name=radio_name,
                    detail=detail,
                    stat=stat,
                    rtable=rtable,
                    rstat=rstat,
                    vap_bssid=vap_bssid,
                )
            )
            continue

        # Multi-radio same-band path: join strictly by unique name or unique channel; never by array index.
        # 1. Join radio_table and radio_table_stats.
        table_unique_names = _unique_index_by_key(
            [(i, _clean_radio_name(e.get('name')) or None) for i, e in enumerate(tables)]
        )
        rstat_unique_names = _unique_index_by_key(
            [(i, _clean_radio_name(e.get('name')) or None) for i, e in enumerate(rstats)]
        )
        matched_tables: set[int] = set()
        matched_rstats: set[int] = set()
        stat_pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

        for name, t_idx in table_unique_names.items():
            rs_idx = rstat_unique_names.get(name)
            if rs_idx is not None:
                matched_tables.add(t_idx)
                matched_rstats.add(rs_idx)
                stat_pairs.append((name, tables[t_idx], rstats[rs_idx]))

        unmatched_table_channels = _unique_index_by_key(
            [(i, _extract_radio_channel(tables[i])) for i in range(len(tables)) if i not in matched_tables]
        )
        unmatched_rstat_channels = _unique_index_by_key(
            [(i, _extract_radio_channel(rstats[i])) for i in range(len(rstats)) if i not in matched_rstats]
        )
        for ch, t_idx in unmatched_table_channels.items():
            rs_idx = unmatched_rstat_channels.get(ch)
            if rs_idx is None:
                continue
            t_name = _clean_radio_name(tables[t_idx].get('name'))
            rs_name = _clean_radio_name(rstats[rs_idx].get('name'))
            if t_name and rs_name and t_name != rs_name:
                continue
            matched_tables.add(t_idx)
            matched_rstats.add(rs_idx)
            stat_pairs.append((t_name or rs_name, tables[t_idx], rstats[rs_idx]))

        for t_idx, entry in enumerate(tables):
            if t_idx not in matched_tables:
                stat_pairs.append((_clean_radio_name(entry.get('name')), entry, {}))
        for rs_idx, entry in enumerate(rstats):
            if rs_idx not in matched_rstats:
                stat_pairs.append((_clean_radio_name(entry.get('name')), {}, entry))

        # 2. Join Official detail_radios with stat_pairs by unique name, then unique channel.
        detail_unique_names = _unique_index_by_key(
            [(i, _clean_radio_name(e.get('name')) or None) for i, e in enumerate(d_list)]
        )
        sp_unique_names = _unique_index_by_key([(i, sp[0] or None) for i, sp in enumerate(stat_pairs)])
        matched_details: set[int] = set()
        matched_sps: set[int] = set()
        # Each record: [radio_name, detail, stat, rtable, rstat]
        records: list[list[Any]] = []

        for name, d_idx in detail_unique_names.items():
            sp_idx = sp_unique_names.get(name)
            if sp_idx is not None:
                matched_details.add(d_idx)
                matched_sps.add(sp_idx)
                _, rtable, rstat = stat_pairs[sp_idx]
                records.append([name, d_list[d_idx], {}, rtable, rstat])

        unmatched_detail_channels = _unique_index_by_key(
            [(i, _extract_radio_channel(d_list[i])) for i in range(len(d_list)) if i not in matched_details]
        )
        unmatched_sp_channels = _unique_index_by_key(
            [
                (i, _extract_radio_channel(stat_pairs[i][2]) or _extract_radio_channel(stat_pairs[i][1]))
                for i in range(len(stat_pairs))
                if i not in matched_sps
            ]
        )
        for ch, d_idx in unmatched_detail_channels.items():
            sp_idx = unmatched_sp_channels.get(ch)
            if sp_idx is None:
                continue
            d_name = _clean_radio_name(d_list[d_idx].get('name'))
            sp_name, rtable, rstat = stat_pairs[sp_idx]
            if d_name and sp_name and d_name != sp_name:
                continue
            matched_details.add(d_idx)
            matched_sps.add(sp_idx)
            records.append([sp_name or d_name, d_list[d_idx], {}, rtable, rstat])

        for d_idx, detail in enumerate(d_list):
            if d_idx not in matched_details:
                records.append([_clean_radio_name(detail.get('name')), detail, {}, {}, {}])
        for sp_idx, (sp_name, rtable, rstat) in enumerate(stat_pairs):
            if sp_idx not in matched_sps:
                records.append([sp_name, {}, {}, rtable, rstat])

        # 3. Join Official stats_radios onto records by unique name, then unique channel.
        # Ambiguous stats entries lacking both unique name and unique channel are not cross-associated.
        if s_list:
            if not records:
                for stat in s_list:
                    records.append([_clean_radio_name(stat.get('name')), {}, stat, {}, {}])
            else:
                stat_unique_names = _unique_index_by_key(
                    [(i, _clean_radio_name(e.get('name')) or None) for i, e in enumerate(s_list)]
                )
                rec_unique_names = _unique_index_by_key([(i, rec[0] or None) for i, rec in enumerate(records)])
                matched_stats: set[int] = set()
                matched_recs_for_stat: set[int] = set()

                for name, s_idx in stat_unique_names.items():
                    rec_idx = rec_unique_names.get(name)
                    if rec_idx is not None:
                        matched_stats.add(s_idx)
                        matched_recs_for_stat.add(rec_idx)
                        records[rec_idx][2] = s_list[s_idx]

                unmatched_stat_channels = _unique_index_by_key(
                    [(i, _extract_radio_channel(s_list[i])) for i in range(len(s_list)) if i not in matched_stats]
                )
                unmatched_rec_channels = _unique_index_by_key(
                    [
                        (
                            i,
                            _extract_radio_channel(records[i][1])
                            or _extract_radio_channel(records[i][4])
                            or _extract_radio_channel(records[i][3]),
                        )
                        for i in range(len(records))
                        if i not in matched_recs_for_stat
                    ]
                )
                for ch, s_idx in unmatched_stat_channels.items():
                    rec_idx = unmatched_rec_channels.get(ch)
                    if rec_idx is None:
                        continue
                    s_name = _clean_radio_name(s_list[s_idx].get('name'))
                    rec_name = records[rec_idx][0]
                    if s_name and rec_name and s_name != rec_name:
                        continue
                    matched_stats.add(s_idx)
                    matched_recs_for_stat.add(rec_idx)
                    records[rec_idx][2] = s_list[s_idx]
                    if not rec_name and s_name:
                        records[rec_idx][0] = s_name

        # 4. Deterministic ordering independent of upstream response order.
        indexed_records = list(enumerate(records))
        indexed_records.sort(
            key=lambda item: (
                0 if item[1][0] else 1,
                item[1][0],
                (
                    _extract_radio_channel(item[1][1])
                    or _extract_radio_channel(item[1][4])
                    or _extract_radio_channel(item[1][3])
                    or 10**9
                ),
                item[0],
            )
        )
        same_band_count = len(indexed_records)

        for ordinal, (_, rec) in enumerate(indexed_records):
            radio_name, detail, stat, rtable, rstat = rec
            vap_bssid = vap_bssid_by_name.get(radio_name) if radio_name else None
            paired.append(
                PairedRadio(
                    band=band,
                    ordinal=ordinal,
                    same_band_count=same_band_count,
                    radio_name=radio_name,
                    detail=detail,
                    stat=stat,
                    rtable=rtable,
                    rstat=rstat,
                    vap_bssid=vap_bssid,
                )
            )

    return paired


def _resolve_radio_admin_status(rtable: dict[str, Any], detail: dict[str, Any]) -> int | None:
    """Derive radio admin_status only from explicit enable/disable configuration fields."""
    for source in (rtable, detail):
        for enable_key in ('enabled', 'enable'):
            val = source.get(enable_key)
            if isinstance(val, bool):
                return ADMIN_STATUS_UP if val else ADMIN_STATUS_DOWN
        for disable_key in ('radio_disabled', 'disabled'):
            val = source.get(disable_key)
            if isinstance(val, bool):
                return ADMIN_STATUS_DOWN if val else ADMIN_STATUS_UP
    return None


def create_radio_interface_metadata(
    device_serial: str,
    *,
    detail_radios: Any,
    stat_device: dict[str, Any] | None,
    is_device_online: bool,
) -> list[InterfaceMetadata]:
    """Create deterministic InterfaceMetadata entries for wireless radios on an AP."""
    paired_radios = pair_device_radios(detail_radios, stat_device=stat_device)
    used_indices: set[int] = set()
    next_fallback_idx = RADIO_INTERFACE_INDEX_FALLBACK_START
    interfaces: list[InterfaceMetadata] = []

    for radio in paired_radios:
        band = radio.band
        detail = radio.detail
        rtable = radio.rtable
        rstat = radio.rstat

        preferred_idx = RADIO_INTERFACE_INDEX_MAP.get(band) if radio.ordinal == 0 else None
        if preferred_idx is not None and preferred_idx not in used_indices:
            idx = preferred_idx
        else:
            while next_fallback_idx in used_indices:
                next_fallback_idx += 1
            idx = next_fallback_idx
            next_fallback_idx += 1
        used_indices.add(idx)

        radio_name_str = radio.radio_name
        if radio_name_str:
            raw_id = radio_name_str
            display_name = f'{radio_name_str} ({band})'
        elif radio.same_band_count > 1:
            raw_id = f'{band}:{radio.ordinal}'
            display_name = f'Radio {band} #{radio.ordinal + 1}'
        else:
            raw_id = band
            display_name = f'Radio {band}'

        id_tags = radio_identity_tags(radio)

        desc_parts: list[str] = []
        wlan_std = detail.get('wlanStandard')
        if isinstance(wlan_std, str) and wlan_std:
            desc_parts.append(wlan_std)
        channel = detail.get('channel')
        if not (isinstance(channel, (int, float)) and not isinstance(channel, bool)):
            channel = rstat.get('channel')
        if isinstance(channel, (int, float)) and not isinstance(channel, bool):
            desc_parts.append(f'ch {int(channel)}')
        width = detail.get('channelWidthMHz')
        if not (isinstance(width, (int, float)) and not isinstance(width, bool)):
            ht = rtable.get('ht')
            if isinstance(ht, str) and ht.isdigit():
                width = int(ht)
        if isinstance(width, (int, float)) and not isinstance(width, bool):
            desc_parts.append(f'{int(width)}MHz')
        description = ' '.join(desc_parts) if desc_parts else None

        mac_address = _clean_mac(rtable.get('mac')) or radio.vap_bssid

        if not is_device_online:
            oper_status = OPER_STATUS_DOWN
        else:
            rstate = rstat.get('state')
            if isinstance(rstate, str) and rstate.strip():
                oper_status = OPER_STATUS_UP if rstate.strip().upper() == 'RUN' else OPER_STATUS_DOWN
            else:
                oper_status = OPER_STATUS_UP
        admin_status = _resolve_radio_admin_status(rtable, detail)

        interfaces.append(
            InterfaceMetadata(
                device_id=device_serial,
                raw_id=raw_id,
                raw_id_type='radio',
                id_tags=id_tags,
                name=display_name,
                description=description,
                mac_address=mac_address,
                index=idx,
                admin_status=admin_status,
                oper_status=oper_status,
                is_physical=True,
            )
        )

    return interfaces


def create_topology_link_metadata(
    device: dict[str, Any],
    *,
    stat_device: dict[str, Any] | None,
    devices_by_uuid: dict[str, dict[str, Any]],
    devices_by_serial: dict[str, dict[str, Any]],
    interfaces_by_key: dict[tuple[str, int], InterfaceMetadata],
) -> TopologyLinkMetadata | None:
    """Create a port-to-port LLDP topology link when both local and remote ports are known."""
    if not isinstance(stat_device, dict):
        return None
    stat_uplink = stat_device.get('uplink')
    if not isinstance(stat_uplink, dict):
        return None

    local_port_idx = stat_uplink.get('port_idx')
    remote_port_idx = stat_uplink.get('uplink_remote_port')
    if not _is_positive_int(local_port_idx) or not _is_positive_int(remote_port_idx):
        return None
    assert isinstance(local_port_idx, int)
    assert isinstance(remote_port_idx, int)

    local_serial = resolve_device_serial(device)
    if not local_serial:
        return None

    parent: dict[str, Any] | None = None
    uplink_mac_serial = normalize_mac_serial(stat_uplink.get('uplink_mac'))
    if uplink_mac_serial:
        parent = devices_by_serial.get(uplink_mac_serial)
    if parent is None:
        official_uplink = device.get('uplink')
        if isinstance(official_uplink, dict):
            parent_uuid = official_uplink.get('deviceId')
            if isinstance(parent_uuid, str) and parent_uuid:
                parent = devices_by_uuid.get(parent_uuid)
    if parent is None:
        return None

    remote_serial = resolve_device_serial(parent)
    if not remote_serial or local_serial == remote_serial:
        return None

    local_iface = interfaces_by_key.get((local_serial, local_port_idx))
    remote_iface = interfaces_by_key.get((remote_serial, remote_port_idx))
    if local_iface is None or remote_iface is None:
        return None

    local_mac = str(device.get('macAddress') or '')
    remote_mac = str(parent.get('macAddress') or '')

    local = TopologyLinkSide(
        device=TopologyLinkDevice(
            dd_id=local_serial,
            id=local_mac or local_serial,
            id_type='mac_address' if local_mac else 'serial',
            name=str(device.get('name') or local_serial),
            ip_address=str(device.get('ipAddress') or '') or None,
        ),
        interface=TopologyLinkInterface(
            dd_id=f'{local_serial}:{local_port_idx}',
            id=str(local_port_idx),
            id_type='interface_index',
            description=local_iface.name,
        ),
    )
    remote = TopologyLinkSide(
        device=TopologyLinkDevice(
            dd_id=remote_serial,
            id=remote_mac or remote_serial,
            id_type='mac_address' if remote_mac else 'serial',
            name=str(parent.get('name') or remote_serial),
            ip_address=str(parent.get('ipAddress') or '') or None,
        ),
        interface=TopologyLinkInterface(
            dd_id=f'{remote_serial}:{remote_port_idx}',
            id=str(remote_port_idx),
            id_type='interface_index',
            description=remote_iface.name,
        ),
    )

    return TopologyLinkMetadata(
        id=f'{local_serial}:{local_port_idx}:{remote_serial}:{remote_port_idx}',
        source_type=TOPOLOGY_SOURCE_TYPE_LLDP,
        local=local,
        remote=remote,
    )


def batch_payloads(
    namespace: str,
    items: Iterable[MetadataItem],
    collect_timestamp: int | None = None,
) -> Iterator[NetworkDevicesMetadata]:
    if collect_timestamp is None:
        collect_timestamp = int(time.time())

    payload = NetworkDevicesMetadata(namespace=namespace, collect_timestamp=collect_timestamp)
    for item in items:
        if payload.size >= PAYLOAD_METADATA_BATCH_SIZE:
            yield payload
            payload = NetworkDevicesMetadata(namespace=namespace, collect_timestamp=collect_timestamp)
        payload.append(item)

    if payload.size > 0:
        yield payload
