# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .constants import (
    GATEWAY_EXACT_MODELS,
    GATEWAY_MODEL_PREFIXES,
    INTEGRATION,
    OPER_STATUS_UNKNOWN,
    OS_NAME,
    PAYLOAD_METADATA_BATCH_SIZE,
    PORT_OPER_STATUS_MAP,
    STATUS_REACHABLE,
    STATUS_UNREACHABLE,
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
    raw_id_type: str = 'name'
    id_tags: list[str]
    name: str
    index: int | None = None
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


class TopologyLinkSide(BaseModel):
    device: TopologyLinkDevice | None = None
    interface: TopologyLinkInterface | None = None


class TopologyLinkMetadata(BaseModel):
    id: str
    source_type: str = 'OTHER'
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


def resolve_device_serial(device: dict[str, Any]) -> str | None:
    """Return the device serial number, falling back to colon/hyphen-stripped uppercase MAC, or None."""
    serial = device.get('serial')
    if isinstance(serial, str) and serial.strip():
        return serial.strip()
    mac = device.get('macAddress')
    if isinstance(mac, str) and mac.strip():
        return mac.replace(':', '').replace('-', '').strip().upper()
    return None


def resolve_device_type(device: dict[str, Any]) -> str:
    """Map UniFi device features and model to a supported Datadog NDM device_type."""
    raw_features = device.get('features')
    if isinstance(raw_features, dict):
        feature_names = set(raw_features.keys())
    elif isinstance(raw_features, list):
        feature_names = {str(f) for f in raw_features}
    else:
        feature_names = set()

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
) -> DeviceMetadata:
    serial = resolve_device_serial(device)
    if serial is None:
        raise ValueError('Cannot build DeviceMetadata without serial or macAddress')
    ip_address = str(device.get('ipAddress') or '')
    name = str(device.get('name') or serial)
    model = str(device.get('model') or '')
    version = str(device.get('firmwareVersion') or '')
    device_type = resolve_device_type(device)
    is_online = str(device.get('state') or '').upper() == 'ONLINE'

    tags = [
        *base_tags,
        f'device_namespace:{namespace}',
        f'device_id:{serial}',
        f'device_hostname:{name}',
        f'site:{site_ref}',
        f'site_name:{site_name}',
        f'device_type:{device_type}',
    ]
    if ip_address:
        tags.append(f'device_ip:{ip_address}')
    if model:
        tags.append(f'device_model:{model}')

    return DeviceMetadata(
        id=serial,
        id_tags=[f'device_namespace:{namespace}', f'device_id:{serial}'],
        tags=tags,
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


def create_interface_metadata(device_serial: str, port: dict[str, Any]) -> InterfaceMetadata | None:
    idx = port.get('idx')
    if not isinstance(idx, int):
        return None
    port_name = f'Port {idx}'
    state = str(port.get('state') or '').upper()
    oper_status = PORT_OPER_STATUS_MAP.get(state, OPER_STATUS_UNKNOWN)
    speed_mbps = port.get('speedMbps')
    speed_bps = int(speed_mbps) * 1_000_000 if isinstance(speed_mbps, (int, float)) else None

    return InterfaceMetadata(
        device_id=device_serial,
        raw_id=port_name,
        id_tags=[f'interface:{port_name}'],
        name=port_name,
        index=idx,
        oper_status=oper_status,
        speed=speed_bps,
        is_physical=True,
    )


def create_topology_link_metadata(
    device: dict[str, Any],
    devices_by_uuid: dict[str, dict[str, Any]],
) -> TopologyLinkMetadata | None:
    uplink = device.get('uplink')
    if not isinstance(uplink, dict):
        return None
    parent_uuid = uplink.get('deviceId')
    if not isinstance(parent_uuid, str) or not parent_uuid:
        return None

    parent = devices_by_uuid.get(parent_uuid)
    if parent is None:
        return None

    local_serial = resolve_device_serial(device)
    remote_serial = resolve_device_serial(parent)
    if not local_serial or not remote_serial or local_serial == remote_serial:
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
    )
    remote = TopologyLinkSide(
        device=TopologyLinkDevice(
            dd_id=remote_serial,
            id=remote_mac or remote_serial,
            id_type='mac_address' if remote_mac else 'serial',
            name=str(parent.get('name') or remote_serial),
            ip_address=str(parent.get('ipAddress') or '') or None,
        ),
    )

    return TopologyLinkMetadata(
        id=f'{local_serial}:{remote_serial}',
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
