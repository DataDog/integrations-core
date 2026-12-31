# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import glob
import os
import re
import time
from collections.abc import Iterator
from typing import Any  # noqa: F401

try:
    import datadog_agent
except ImportError:
    from datadog_checks.base.stubs import datadog_agent

from datadog_checks.base import AgentCheck, is_affirmative  # noqa: F401
from datadog_checks.base.errors import SkipInstanceError

from . import ethtool
from .metrics import BER_COUNTERS, IB_COUNTERS, PHY_HEALTH_COUNTERS, RDMA_COUNTERS, STATUS_COUNTERS
from .port_capabilities import TransientLookupError, query_port_max_capabilities

DEVICE_TAG_FILES = (
    ("fw_ver", "firmware_version", False),
    ("hca_type", "hca_type", False),
    ("board_id", "board_id", False),
    ("node_type", "node_type", True),
)
RATE_MULTIPLIERS = {
    "": 1,
    "k": 1_000,
    "m": 1_000_000,
    "g": 1_000_000_000,
}
# IBTA defines PortXmitData/PortRcvData in units of 4-byte words, not octets, and the
# kernel applies the division itself (see >> 2 in mlx5's pma_cnt_ext_assign and
# pma_cnt_ext_assign_ppcnt). metadata.csv declares these metrics in bytes, so the raw
# sysfs value must be scaled back up. The divisor is a fixed 4 per spec, independent of
# link width, so this is a constant rather than something derived from the port rate.
COUNTER_MULTIPLIERS = {
    "port_rcv_data": 4,
    "port_xmit_data": 4,
}
DEFAULT_INFINIBAND_PATH = '/sys/class/infiniband'
HOST_INFINIBAND_PATH = '/host/sys/class/infiniband'
TAG_VALUE_RE = re.compile(r'[^a-z0-9_.-]+')
# Kernel rate_show() format: "400 Gb/sec (4X NDR)" -- negotiated rate, then the
# active lane count and generation. The parenthetical is optional in the regex
# because the rate alone is still meaningful when it cannot be parsed.
RATE_RE = re.compile(
    r'^\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<prefix>[kmg]?)b/sec\b(?:\s*\((?P<width>\d+)\s*X)?',
    re.IGNORECASE,
)
# Port state numeric values, from the kernel's state table in sysfs.c. Only an
# ACTIVE port reports a negotiated rate and width worth comparing.
PORT_STATE_ACTIVE = '4'
# Backoff for port capability lookups that may succeed later (driver, umad or
# netdev still appearing). It doubles per failure up to the maximum.
CAPABILITY_RETRY_INITIAL_SECONDS = 60
CAPABILITY_RETRY_MAX_SECONDS = 3600
# Successful capability lookups are refreshed periodically so a transceiver swap
# that changes ethtool's supported link modes does not stay stale until restart.
CAPABILITY_CACHE_TTL_SECONDS = 3600


class InfinibandCheck(AgentCheck):
    # This will be the prefix of every metric and service check the integration sends
    __NAMESPACE__ = 'infiniband'

    def __init__(self, name, init_config, instances):
        # This check ships as part of the GPU monitoring SKU; only run it when GPU
        # monitoring is on. Raised before any other setup so a disabled instance does
        # no sysfs work and is skipped by the loader rather than reported as an error.
        if not is_affirmative(datadog_agent.get_config('gpu.enabled')):
            raise SkipInstanceError("GPU monitoring (gpu.enabled) is not enabled.")

        super(InfinibandCheck, self).__init__(name, init_config, instances)
        self.tags = self.instance.get('tags', [])
        self.base_path = self.instance.get('infiniband_path')
        # With no configured path, the check picks one itself, and picks again on every run: on
        # Kubernetes GPU nodes a driver DaemonSet can load the RDMA driver after the Agent starts.
        self.auto_path = self.base_path is None
        if self.auto_path:
            self.base_path = self._choose_base_path()

        # Allow for additional counters to be collected if configured
        self.additional_counters = set(self.instance.get('additional_counters', []))
        self.additional_hw_counters = set(self.instance.get('additional_hw_counters', []))

        # Allow for specific counters to be excluded if configured
        self.exclude_counters = set(self.instance.get('exclude_counters', []))
        self.exclude_hw_counters = set(self.instance.get('exclude_hw_counters', []))
        self.exclude_status_counters = set(self.instance.get('exclude_status_counters', []))

        # Allow for specific devices to be excluded if configured
        self.exclude_devices = set(self.instance.get('exclude_devices', []))

        # Configure how metrics should be collected
        self.collection_type = self.instance.get('collection_type', 'gauge')
        if self.collection_type not in ['gauge', 'monotonic_count', 'both']:
            raise Exception("collection_type must be one of: 'gauge', 'monotonic_count', 'both'")

        # Cache per-port hardware capabilities as (capabilities, expires_at_monotonic).
        # Permanent misses (None, None) use expires_at=None (never retried); successful
        # lookups expire after CAPABILITY_CACHE_TTL_SECONDS so media/transceiver swaps
        # refresh. Transient failures are tracked separately with exponential backoff.
        self._port_capabilities_cache: dict[
            tuple[str, str, str], tuple[tuple[float | None, int | None], float | None]
        ] = {}
        self._port_capabilities_retry: dict[tuple[str, str, str], tuple[float, float]] = {}

        # Last netdev (and its ifindex) that each port's PHY counters were submitted
        # from: monotonic_count totals from a different source are unrelated and must not
        # be submitted in the interval that follows an interface change.
        self._phy_metric_sources: dict[tuple[str, str], tuple[str, str | None]] = {}

        # Last ethtool PHY counter sample per (device, port), storing
        # (netdev, ifindex, counters) so the BER baseline resets if the port switches to
        # a different netdev or if the interface is rebound with the same name.
        self._phy_samples: dict[tuple[str, str], tuple[str, str | None, dict[str, int]]] = {}

        # Test to see if the path exist. In containerized environments it's customary to mount it to /host
        if not self.auto_path and not os.path.exists(self.base_path):
            alternative_path = os.path.join('/host', self.base_path.lstrip('/'))
            if os.path.exists(alternative_path):
                self.base_path = alternative_path
            else:
                raise Exception(f"Path {self.base_path} and {alternative_path} does not exist")

        if self.base_path is not None:
            self.log.info("Using InfiniBand path: %s", self.base_path)

    def _choose_base_path(self) -> str | None:
        # A containerized Agent sees /sys/class/infiniband through its own network namespace,
        # where the kernel exposes each RDMA device as a compat device. Compat devices have the
        # ports but not their counters and hw_counters groups (setup_port() in
        # drivers/infiniband/core/sysfs.c creates both only on the full device), so every
        # traffic counter would be missing. The host's sysfs, mounted at /host/sys, has them.
        # In exclusive netns mode the container sees no devices at all, and the host path helps too.
        # Neither path exists until the RDMA core module loads, which a driver DaemonSet can do after
        # the Agent starts. Return None then, so check() reports it on each run until a path appears.
        if self._has_readable_device(HOST_INFINIBAND_PATH):
            return HOST_INFINIBAND_PATH
        for path in (DEFAULT_INFINIBAND_PATH, HOST_INFINIBAND_PATH):
            if os.path.exists(path):
                return path
        return None

    @staticmethod
    def _has_readable_device(path: str) -> bool:
        # The device entries are relative symlinks into ../../devices, so they resolve only when the
        # whole host /sys is mounted. A partial mount of just the class directory lists devices whose
        # ports can't be read; don't prefer such a path over /sys/class/infiniband.
        try:
            return any(os.path.isdir(os.path.join(path, device, "ports")) for device in os.listdir(path))
        except OSError:
            return False

    def check(self, _):
        if self.auto_path:
            base_path = self._choose_base_path()
            if base_path is None:
                raise Exception(f"Path {DEFAULT_INFINIBAND_PATH} and {HOST_INFINIBAND_PATH} does not exist")
            if base_path != self.base_path:
                self.log.info("Using InfiniBand path: %s", base_path)
                self.base_path = base_path

        for device in os.listdir(self.base_path):
            # Skip excluded devices
            if device in self.exclude_devices:
                self.log.debug("Skipping device %s as it is in the exclude list", device)
                continue

            dev_path = os.path.join(self.base_path, device, "ports")
            if not os.path.isdir(dev_path):
                self.log.debug("Skipping device %s as it does not have a ports directory", device)
                continue

            device_tags = self._get_device_tags(os.path.join(self.base_path, device))
            for port in os.listdir(dev_path):
                self._collect_counters(device, port, device_tags)

    def _collect_counters(self, device, port, device_tags):
        port_path = os.path.join(self.base_path, device, "ports", port)
        tags = self.tags + ["device:" + device, "port:" + port] + device_tags
        link_layer_tag = self._get_link_layer_tag(port_path)
        if link_layer_tag:
            tags.append(link_layer_tag)
        gid_tags = self._get_gid_attr_tags(port_path)
        tags.extend(gid_tags)

        link_layer = link_layer_tag.split(":", 1)[1] if link_layer_tag else None
        netdev = self._get_port_netdev(port_path)

        self._collect_port_rate(device, port, port_path, tags, link_layer, netdev)
        self._collect_counter_metrics(port_path, tags)
        self._collect_hw_counter_metrics(port_path, tags)
        self._collect_status_metrics(port_path, tags)
        self._collect_phy_health_metrics(device, port, port_path, tags)

    def _read_sysfs_file(self, file_path):
        try:
            with open(file_path, "r") as f:
                return f.read().strip()
        except OSError as e:
            self.log.debug("Failed to read value from %s: %s", file_path, e)
            return None

    def _normalize_tag_value(self, value, *, strip_prefix=False):
        if strip_prefix and ":" in value:
            value = value.split(":", 1)[1]
        value = TAG_VALUE_RE.sub("_", value.strip().lower()).strip("_")
        return value or None

    def _append_tag(self, tags, tag):
        if tag and tag not in tags:
            tags.append(tag)

    def _get_file_tag(self, file_path, tag_name, *, strip_prefix=False):
        value = self._read_sysfs_file(file_path)
        if value is None:
            return None

        tag_value = self._normalize_tag_value(value, strip_prefix=strip_prefix)
        if tag_value is None:
            return None

        return f"{tag_name}:{tag_value}"

    def _get_device_tags(self, device_path):
        tags = []
        for file_name, tag_name, strip_prefix in DEVICE_TAG_FILES:
            tag = self._get_file_tag(os.path.join(device_path, file_name), tag_name, strip_prefix=strip_prefix)
            self._append_tag(tags, tag)
        return tags

    def _get_link_layer_tag(self, port_path):
        return self._get_file_tag(os.path.join(port_path, "link_layer"), "link_layer")

    def _get_gid_attr_tags(self, port_path):
        gid_attrs_path = os.path.join(port_path, "gid_attrs")
        tags = []
        for ndev_path in sorted(glob.glob(os.path.join(gid_attrs_path, "ndevs", "*"))):
            gid_index = os.path.basename(ndev_path)
            self._append_tag(tags, self._get_file_tag(ndev_path, "netdev"))
            self._append_tag(tags, self._get_file_tag(os.path.join(gid_attrs_path, "types", gid_index), "gid_type"))
        return tags

    def _get_port_netdev(self, port_path):
        # Interface names can contain characters the netdev tag normalizes away
        # (for example upper case), and SIOCETHTOOL needs the real kernel name,
        # so read the raw value instead of recovering it from the tag.
        gid_attrs_path = os.path.join(port_path, "gid_attrs")
        for ndev_path in sorted(glob.glob(os.path.join(gid_attrs_path, "ndevs", "*"))):
            value = self._read_sysfs_file(ndev_path)
            if value:
                return value
        return None

    def _parse_port_rate(self, rate: str) -> tuple[float | None, int | None]:
        """Parse a `rate` sysfs file into (bits per second, active lane count).

        The lane count is `None` when the parenthetical width is missing or
        unparsable; the rate is still returned.
        """
        match = RATE_RE.match(rate)
        if not match:
            return None, None

        value = float(match.group("value")) * RATE_MULTIPLIERS[match.group("prefix").lower()]
        width = match.group("width")
        return value, int(width) if width is not None else None

    def _get_port_max_capabilities(
        self, device: str, port: str, link_layer: str | None, netdev: str | None
    ) -> tuple[float | None, int | None]:
        # Derive the sysfs class root (for example /sys/class) from the base path
        # so a containerized Agent reading /host/sys/class/infiniband also finds
        # /host/sys/class/infiniband_mad, not the container's own view.
        sysfs_class_root = os.path.dirname(self.base_path.rstrip("/"))
        key = (sysfs_class_root, device, port)
        now = time.monotonic()
        cached = self._port_capabilities_cache.get(key)
        if cached is not None:
            cached_caps, expires_at = cached
            if expires_at is None or now < expires_at:
                return cached_caps

        retry = self._port_capabilities_retry.get(key)
        if retry is not None and now < retry[0]:
            return cached[0] if cached is not None else (None, None)

        try:
            capabilities = query_port_max_capabilities(device, port, link_layer, netdev, sysfs_class_root)
            if (
                cached is not None
                and capabilities == (None, None)
                and cached[1] is not None
                and now < cached[1] + CAPABILITY_CACHE_TTL_SECONDS
            ):
                raise TransientLookupError("capability refresh returned no data")
        except TransientLookupError as e:
            delay = (
                min(retry[1] * 2, CAPABILITY_RETRY_MAX_SECONDS)
                if retry is not None
                else CAPABILITY_RETRY_INITIAL_SECONDS
            )
            self._port_capabilities_retry[key] = (now + delay, delay)
            self.log.debug(
                "Max link capabilities of %s port %s not available yet (%s), retrying in %ds", device, port, e, delay
            )
            return cached[0] if cached is not None else (None, None)

        self._port_capabilities_retry.pop(key, None)
        is_miss = capabilities == (None, None)
        expires_at = None if is_miss else now + CAPABILITY_CACHE_TTL_SECONDS
        self._port_capabilities_cache[key] = (capabilities, expires_at)
        return capabilities

    def _collect_port_rate(
        self,
        device: str,
        port: str,
        port_path: str,
        tags: list[str],
        link_layer: str | None,
        netdev: str | None,
    ) -> None:
        rate = self._read_sysfs_file(os.path.join(port_path, "rate"))
        if rate is None:
            return

        value, width = self._parse_port_rate(rate)
        if value is None:
            self.log.debug("Failed to parse port rate from %s: %s", port_path, rate)
            return

        self.gauge("port.rate", value, tags)
        if width is not None:
            self.gauge("port.width.current", width, tags)

        rate_max, width_max = self._get_port_max_capabilities(device, port, link_layer, netdev)
        if rate_max is None and width_max is not None and value and width:
            rate_max = value / width * width_max
        if width_max is None and rate_max is None:
            return

        if width_max is not None:
            self.gauge("port.width.max", width_max, tags)
        if rate_max is not None:
            self.gauge("port.rate.max", rate_max, tags)

        # A non-ACTIVE port reports fallback width and rate values, and a link that
        # is down is already covered by the port_state monitor; only a link that is
        # up counts as degraded bandwidth.
        state = self._read_sysfs_file(os.path.join(port_path, "state"))
        is_active = state is not None and state.split(":", 1)[0].strip() == PORT_STATE_ACTIVE

        # On Ethernet/RoCE, mlx5 can report a full-rate 2-lane link (e.g. 50G CR2) as
        # "50 Gb/sec (1X HDR)" in RDMA sysfs, and a port may also support multiple lane
        # counts at its top rate (e.g. 100G CR2 and CR4). When a RoCE port reaches its
        # max supported rate, do not flag it as degraded on width alone.
        rate_degraded = rate_max is not None and value < rate_max
        width_degraded = (
            width is not None
            and width_max is not None
            and width < width_max
            and not (link_layer == "ethernet" and rate_max is not None and value >= rate_max)
        )
        degraded = is_active and (rate_degraded or width_degraded)
        self.gauge("port.degraded", 1.0 if degraded else 0.0, tags)

    def _log_absent_counters(
        self, counters_path: str, found: set[str], configured: set[str], additional: set[str]
    ) -> None:
        # Under glob-and-filter a misspelled or driver-inappropriate counter name yields no
        # metric, no warning and no error -- it looks exactly like a counter the hardware does
        # not expose. Surfacing the difference is the only way this kind of drift stays
        # visible, whether it originates in our own allowlists or a user's additional_* option.
        absent = (configured | additional) - found
        if absent:
            self.log.debug(
                "%d counters configured but not found in %s: %s",
                len(absent),
                counters_path,
                ", ".join(sorted(absent)),
            )

    def _collect_counter_metrics(self, port_path, tags):
        counters_path = os.path.join(port_path, "counters")
        if not os.path.isdir(counters_path):
            self.log.debug("Skipping device %s as counters directory does not exist", counters_path)
            return

        found = set()
        for file in glob.glob(f"{counters_path}/*"):
            filename = os.path.basename(file)
            found.add(filename)
            if (
                filename in IB_COUNTERS or filename in self.additional_counters
            ) and filename not in self.exclude_counters:
                self._submit_counter_metric(file, filename, tags)

        self._log_absent_counters(counters_path, found, IB_COUNTERS, self.additional_counters)

    def _collect_hw_counter_metrics(self, port_path, tags):
        hw_counters_path = os.path.join(port_path, "hw_counters")
        if not os.path.isdir(hw_counters_path):
            self.log.debug("Skipping device %s as hw_counters directory does not exist", hw_counters_path)
            return

        found = set()
        for file in glob.glob(f"{hw_counters_path}/*"):
            filename = os.path.basename(file)
            found.add(filename)
            if (
                filename in RDMA_COUNTERS or filename in self.additional_hw_counters
            ) and filename not in self.exclude_hw_counters:
                self._submit_counter_metric(file, f"rdma.{filename}", tags)

        self._log_absent_counters(hw_counters_path, found, RDMA_COUNTERS, self.additional_hw_counters)

    def _collect_status_metrics(self, port_path, tags):
        for status_file in STATUS_COUNTERS:
            if status_file in self.exclude_status_counters:
                self.log.debug("Skipping status counter %s as it is in the exclude list", status_file)
                continue
            file_path = os.path.join(port_path, status_file)
            if os.path.exists(file_path):
                with open(file_path, "r") as f:
                    content = f.read().strip()
                    # "4: ACTIVE" - split to get value and state
                    parts = content.split(":", 1)
                    value = int(parts[0].strip())
                    metric_tags = list(tags)

                    # Add state as a tag if it exists. The kernel's phys_state table holds
                    # CamelCase names plus "Phy Test" (internal space) and "<unknown>", so the
                    # raw string has to be normalized like every other tag this check emits or
                    # it produces malformed tag values. Note normalization lowercases but does
                    # not split CamelCase, so LinkErrorRecovery becomes "linkerrorrecovery" --
                    # the shipped monitors filter on that spelling.
                    if len(parts) > 1:
                        state = self._normalize_tag_value(parts[1])
                        if state:
                            self._append_tag(metric_tags, f"port_{status_file}:{state}")

                    if self.collection_type in {'gauge', 'both'}:
                        self.gauge(f"port_{status_file}", value, metric_tags)

                    if self.collection_type in {'monotonic_count', 'both'}:
                        self.monotonic_count(f"port_{status_file}.count", value, metric_tags)

    def _get_netdev_sysfs_root(self) -> str:
        # Derive the sysfs net root corresponding to self.base_path (/sys/class/infiniband
        # -> /sys/class/net; /host/sys/class/infiniband -> /host/sys/class/net). The path
        # is resolved first so a symlinked infiniband_path (/mnt/rdma ->
        # /sys/class/infiniband) does not derive an invented net root next to the symlink.
        return os.path.join(os.path.dirname(os.path.realpath(self.base_path)), "net")

    def _is_same_netns_interface(self, netdev: str) -> bool:
        # SIOCETHTOOL resolves interface names in the Agent's own network namespace, so a
        # candidate must be an interface of that namespace. sysfs net directories are
        # network-namespace tagged: /sys/class/net lists the reading namespace, so a
        # missing local entry means the discovered interface is not visible here. When
        # the discovered sysfs root is another mount of the host sysfs (under /host), its
        # ifindex and address must also match, which rejects colliding names across
        # namespaces.
        discovered_root = self._get_netdev_sysfs_root()
        discovered_ifindex = self._read_sysfs_file(os.path.join(discovered_root, netdev, "ifindex"))
        local_ifindex = self._read_sysfs_file(os.path.join("/sys/class/net", netdev, "ifindex"))
        if discovered_ifindex is None or local_ifindex is None or discovered_ifindex != local_ifindex:
            return False
        if os.path.normpath(discovered_root) == "/sys/class/net":
            return True
        discovered_address = self._read_sysfs_file(os.path.join(discovered_root, netdev, "address"))
        local_address = self._read_sysfs_file(os.path.join("/sys/class/net", netdev, "address"))
        return discovered_address is not None and discovered_address == local_address

    def _get_netdev_ifindex(self, netdev: str) -> str | None:
        return self._read_sysfs_file(os.path.join(self._get_netdev_sysfs_root(), netdev, "ifindex"))

    def _get_netdev_dev_port(self, device_netdevs_path: str, netdev: str) -> int | None:
        # dev_port identifies the physical port a netdev belongs to (0-indexed, like the
        # IB port number minus one). Older kernels expose it as the hexadecimal dev_id.
        for file_name in ("dev_port", "dev_id"):
            value = self._read_sysfs_file(os.path.join(device_netdevs_path, netdev, file_name))
            if value:
                try:
                    return int(value, 0)
                except ValueError:
                    continue
        return None

    def _iter_phy_netdev_candidates(self, device: str, port: str, port_path: str) -> Iterator[str]:
        # Netdev candidates for the ethtool PHY counters, lazily, in priority order. The
        # kernel's own association of the RDMA device to its netdevs (device/net) names
        # the mlx5 function's netdev directly: the PF on bonded RoCE ports, where the GID
        # netdev is the bond and does not pass ethtool stats through, and the IPoIB
        # netdev on InfiniBand ports, where the GID netdevs are empty. Each device/net
        # entry's dev_port is checked against this IB port (int(port) - 1) so a multiport
        # RDMA device never attributes one port's netdev to another port; when dev_port
        # is unavailable, the unverified fallback is only allowed when both device/net
        # and the RDMA device itself have a single entry. The GID netdevs are yielded as
        # a fallback, which also avoids reading the ndevs files (hundreds on RoCE ports,
        # most of them unreadable) when a device/net candidate already exposes counters.
        device_netdevs_path = os.path.join(self.base_path, device, "device", "net")
        if os.path.isdir(device_netdevs_path):
            try:
                netdevs = sorted(os.listdir(device_netdevs_path))
            except OSError:
                netdevs = []
            try:
                expected_dev_port: int | None = int(port) - 1
            except ValueError:
                expected_dev_port = None
            for netdev in netdevs:
                if expected_dev_port is None:
                    continue
                dev_port = self._get_netdev_dev_port(device_netdevs_path, netdev)
                if dev_port is not None:
                    if dev_port != expected_dev_port:
                        continue
                else:
                    if len(netdevs) != 1:
                        continue
                    try:
                        rdma_ports = os.listdir(os.path.dirname(port_path))
                    except OSError:
                        continue
                    if rdma_ports != [port]:
                        continue
                yield netdev
        for ndev_path in sorted(glob.glob(os.path.join(port_path, "gid_attrs", "ndevs", "*"))):
            netdev = self._read_sysfs_file(ndev_path)
            if netdev:
                yield netdev

    def _collect_phy_health_metrics(self, device: str, port: str, port_path: str, tags: list[str]) -> None:
        netdev = None
        stats = {}
        for candidate in self._iter_phy_netdev_candidates(device, port, port_path):
            if not self._is_same_netns_interface(candidate):
                self.log.debug(
                    "Skipping ethtool candidate %s for %s %s: interface does not match local network namespace",
                    candidate,
                    device,
                    port,
                )
                continue
            candidate_stats = ethtool.get_ethtool_stats(candidate)
            if any(counter in candidate_stats for counter in PHY_HEALTH_COUNTERS):
                netdev, stats = candidate, candidate_stats
                break

        if netdev is None:
            self._phy_samples.pop((device, port), None)
            self.log.debug("Skipping PHY health metrics for %s %s as no netdev exposes them", device, port)
            return

        ifindex = self._get_netdev_ifindex(netdev)

        # Submit the monotonic_count flavours only when this interval's counters come
        # from the same interface instance as the previous submission: a replacement
        # interface's cumulative totals are unrelated to the previous ones, and
        # submitting them would fabricate a spike of "new" events.
        source_key = (device, port)
        source = (netdev, ifindex)
        submit_counts = self._phy_metric_sources.get(source_key) in (None, source)
        self._phy_metric_sources[source_key] = source

        for counter, metric in PHY_HEALTH_COUNTERS.items():
            if counter not in stats:
                continue
            value = stats[counter]
            if self.collection_type in {'gauge', 'both'}:
                self.gauge(metric, value, tags)

            if submit_counts and self.collection_type in {'monotonic_count', 'both'}:
                self.monotonic_count(f"{metric}.count", value, tags)

        self._submit_phy_ber_metrics(device, port, netdev, ifindex, stats, tags)

    def _submit_phy_ber_metrics(
        self,
        device: str,
        port: str,
        netdev: str,
        ifindex: str | None,
        stats: dict[str, int],
        tags: list[str],
    ) -> None:
        """
        Submit the pre-FEC (raw) and post-FEC (effective) bit error ratios of a port.

        The ratios are the deltas of the ethtool PHY error counters over the delta of
        rx_bits_phy between two collections, per the kernel's mlx5 counter docs. No ratio
        is submitted on the first collection, when rx_bits_phy is not exposed, when the
        backing netdev or its ifindex changes, or when a counter went backwards since the
        last collection (adapter reset): the deltas of that interval cannot be trusted.
        """
        sample_key = (device, port)
        if 'rx_bits_phy' not in stats:
            self._phy_samples.pop(sample_key, None)
            self.log.debug("Cannot compute bit error ratios for %s %s as rx_bits_phy is not exposed", device, port)
            return

        previous_entry = self._phy_samples.get(sample_key)
        current = {counter: stats[counter] for counter in BER_COUNTERS if counter in stats}
        self._phy_samples[sample_key] = (netdev, ifindex, current)
        if not previous_entry or previous_entry[0] != netdev or previous_entry[1] != ifindex:
            return
        previous = previous_entry[2]

        bits_delta = current['rx_bits_phy'] - previous['rx_bits_phy']
        if bits_delta <= 0:
            # No traffic or the counters were reset since the last collection.
            return

        ber_metrics = {
            'phy.ber.raw': 'rx_corrected_bits_phy',
            'phy.ber.effective': 'rx_pcs_symbol_err_phy',
        }
        for metric, counter in ber_metrics.items():
            if counter not in current or counter not in previous:
                continue
            error_delta = current[counter] - previous[counter]
            if error_delta >= 0:
                self.gauge(metric, error_delta / bits_delta, tags)

    def _submit_counter_metric(self, file_path, metric_name, tags):
        raw_value = self._read_sysfs_file(file_path)
        if raw_value is None:
            return

        value = int(raw_value) * COUNTER_MULTIPLIERS.get(metric_name, 1)
        if self.collection_type in {'gauge', 'both'}:
            self.gauge(metric_name, value, tags)

        if self.collection_type in {'monotonic_count', 'both'}:
            self.monotonic_count(f"{metric_name}.count", value, tags)
