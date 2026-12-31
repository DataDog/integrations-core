# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from datadog_checks.base import is_affirmative
from datadog_checks.nutanix.metrics import (
    CLUSTER_STATS_METRICS,
    DEGRADED_DISK_STATUSES,
    HOST_STATS_METRICS,
    HOST_STORAGE_STAT_KEYS,
    VM_STATS_METRICS,
)
from datadog_checks.nutanix.resource_filters import should_collect_resource
from datadog_checks.nutanix.utils import get_nested

if TYPE_CHECKING:
    from datadog_checks.nutanix.check import NutanixCheck


def _normalize_tag_value(value: object) -> str:
    """Lowercase ``value``; missing values fall back to ``$unknown`` (the API's spec sentinel)."""
    return value.lower() if isinstance(value, str) and value else "$unknown"


@dataclass
class ClusterCapacity:
    """Accumulator for cluster-level capacity metrics aggregated from hosts and VMs."""

    # Host capacity totals
    total_cores: int = 0
    total_threads: int = 0
    total_memory_bytes: int = 0

    # VM allocation totals
    vcpus_allocated: int = 0
    memory_allocated_bytes: int = 0

    def reset(self) -> None:
        """Reset all accumulators to zero."""
        self.total_cores = 0
        self.total_threads = 0
        self.total_memory_bytes = 0
        self.vcpus_allocated = 0
        self.memory_allocated_bytes = 0

    def add_host(self, cores: int, threads: int, memory_bytes: int) -> None:
        """Add host capacity to cluster totals."""
        self.total_cores += cores
        self.total_threads += threads
        self.total_memory_bytes += memory_bytes

    def add_vm(self, vcpus: int, memory_bytes: int) -> None:
        """Add VM allocation to cluster totals."""
        self.vcpus_allocated += vcpus
        self.memory_allocated_bytes += memory_bytes


class InfrastructureMonitor:
    def __init__(self, check: NutanixCheck):
        self.check = check
        self._pc_label = f"PC:{self.check.pc_ip}"
        excluded_keys = self.check.config.excluded_host_tags or ()
        if invalid := [key for key in excluded_keys if ":" in key]:
            self.check.log.error(
                "[%s] excluded_host_tags expects tag keys, not key:value tags; these entries never match: %s",
                self._pc_label,
                invalid,
            )
        # Datadog lowercases tag keys, so users copy them from the UI in lowercase.
        self._excluded_host_tags = frozenset(key.lower() for key in excluded_keys)
        self.external_tags = []
        self.cluster_names = {}  # cluster_id -> cluster_name
        self.host_names = {}  # host_id -> host_name
        self.categories = {}  # category_id -> category object
        self.collection_time_window = None
        # Entity counters
        self.cluster_count = 0
        self.host_count = 0
        self.vm_count = 0
        # Cluster capacity accumulator
        self._cluster_capacity = ClusterCapacity()
        # VM cache keyed by host ID. Populated up-front by _build_vms_by_host_cache
        # (batch mode) or lazily per-host by _get_vms_for_host (non-batch mode).
        # In batch mode the "" key holds hostless VMs (no host assignment).
        self._vms_by_host: dict[str, list[dict]] = {}
        self._disks_by_host: dict[str, list[dict]] = {}
        self._vm_clusters: dict[str, str | None] | None = None

    def reset_state(self) -> None:
        """Reset all caches and counters for a new collection run."""
        self.cluster_names = {}
        self.host_names = {}
        self.categories = {}
        self.external_tags = []
        self.collection_time_window = None
        self.cluster_count = 0
        self.host_count = 0
        self.vm_count = 0
        self._cluster_capacity.reset()
        self._vms_by_host = {}
        self._disks_by_host = {}
        self._vm_clusters = None

    def collect_cluster_metrics(self) -> None:
        """Collect metrics from all Nutanix clusters."""
        # Fetch and cache categories for VM tagging
        try:
            categories = self._list_categories()
        except Exception:
            self.check.log.exception("[%s] Failed to fetch categories", self._pc_label)
            categories = []

        self.check.log.info("[%s] Found %d categories", self._pc_label, len(categories))
        for category in categories:
            category_id = category.get("extId")
            if category_id and should_collect_resource(
                'category', category, self.check.resource_filters, self.check.log
            ):
                self.categories[category_id] = category

        try:
            clusters = self._list_clusters()
        except Exception:
            self.check.log.exception("[%s] Failed to fetch clusters, aborting", self._pc_label)
            return

        if not clusters:
            self.check.log.warning("[%s] No clusters found", self._pc_label)
            return

        self.check.log.info("[%s] Found %d clusters", self._pc_label, len(clusters))

        # Cache cluster names for VM/audit tagging
        for cluster in clusters:
            cluster_id, cluster_name = cluster.get("extId"), cluster.get("name")
            if cluster_id and cluster_name:
                self.cluster_names[cluster_id] = cluster_name

        if self.check.config.batch_vm_collection:
            try:
                self._build_vms_by_host_cache()
                self.check.log.info("[%s] Cached VMs for %d hosts", self._pc_label, len(self._vms_by_host))
            except Exception:
                self.check.log.exception("[%s] Failed to build VM cache", self._pc_label)

        try:
            self._build_disks_by_host_cache()
            self.check.log.info(
                "[%s] Cached %d disks across %d hosts",
                self._pc_label,
                sum(len(disks) for disks in self._disks_by_host.values()),
                len(self._disks_by_host),
            )
        except Exception:
            self.check.log.exception("[%s] Failed to build disk cache", self._pc_label)

        # Process each cluster
        processed, skipped = 0, 0
        for cluster in clusters:
            cluster_id = cluster.get("extId")
            cluster_name = cluster.get("name")
            cluster_label = cluster_name or "unknown"

            if self._is_prism_central_cluster(cluster):
                self.check.log.info("[%s] Skipping Prism Central cluster: %s", self._pc_label, cluster_label)
                self._collect_pc_version_metadata(cluster)
                skipped += 1
                continue

            if not should_collect_resource("cluster", cluster, self.check.resource_filters, self.check.log):
                skipped += 1
                continue

            if not cluster_id:
                self.check.log.warning("[%s] Cluster %s has no extId, skipping", self._pc_label, cluster_label)
                skipped += 1
                continue

            if not cluster_name:
                self.check.log.warning("[%s] Cluster %s has no name, skipping", self._pc_label, cluster_id)
                skipped += 1
                continue

            self.check.log.info("[%s][%s] Processing cluster", self._pc_label, cluster_name)

            try:
                cluster_tags = self.check.base_tags + self._extract_cluster_tags(cluster)
                self._report_cluster_metrics(cluster_id, cluster_name, cluster, cluster_tags)

                vm_stats = self._get_vm_stats_by_cluster_id(cluster_id, cluster_name)
                hosts = self._list_hosts_by_cluster(cluster_id)
                self._process_hosts(hosts, cluster_id, cluster_tags, vm_stats, cluster_name)
                self._report_cluster_capacity_metrics(hosts, cluster_id, cluster_tags)

                self.cluster_count += 1
                processed += 1
            except Exception:
                self.check.log.exception(
                    "[%s][%s] Failed to process cluster (id=%s)", self._pc_label, cluster_name, cluster_id
                )

        if skipped > 0:
            self.check.log.info("[%s] Processed %d clusters (%d skipped)", self._pc_label, processed, skipped)
        else:
            self.check.log.info("[%s] Processed %d clusters", self._pc_label, processed)

    def _is_prism_central_cluster(self, cluster: dict) -> bool:
        """Check if cluster is a Prism Central cluster (should be skipped)."""
        cluster_function = get_nested(cluster, "config/clusterFunction") or []
        return "PRISM_CENTRAL" in cluster_function

    def _collect_pc_version_metadata(self, pc_cluster: dict) -> None:
        """Collect and report version metadata from the Prism Central cluster."""
        version = get_nested(pc_cluster, "config/buildInfo/version")
        if version:
            self.check.set_metadata(
                'version',
                version,
                scheme='regex',
                pattern=r'(?P<major>\d+)\.(?P<minor>\d+)',
                final_scheme='semver',
            )

    def _report_cluster_metrics(
        self, cluster_id: str, cluster_name: str, cluster: dict, cluster_tags: list[str]
    ) -> None:
        """Report basic metrics and time-series stats for a cluster."""
        self._report_cluster_basic_metrics(cluster, cluster_tags)
        self._report_cluster_stats(cluster_name, cluster_id, cluster_tags)

    def _process_vm(self, vm: dict, vm_stats_dict: dict[str, list[dict]], cluster_name: str) -> bool:
        """Report metrics for a single VM if it passes filters."""
        vm_id = vm.get("extId")
        vm_name = vm.get("name")
        if not vm_id:
            self.check.log.warning("[%s][%s] VM %s has no extId, skipping", self._pc_label, cluster_name, vm_name)
            return False
        if not vm_name:
            self.check.log.warning("[%s][%s] VM %s has no name, skipping", self._pc_label, cluster_name, vm_id)
            return False

        if not self._should_collect_vm(vm):
            return False

        display_hostname = self._transform_hostname(vm_name)

        vm_tags = self.check.base_tags + self._extract_vm_tags(vm)
        self._set_external_tags_for_host(display_hostname, vm_tags)
        self._report_vm_basic_metrics(vm, display_hostname, vm_tags)
        self._report_vm_stats(vm_id, display_hostname, vm_tags, vm_stats_dict, cluster_name)
        return True

    def _report_vm_basic_metrics(self, vm: dict, vm_name: str, vm_tags: list[str]) -> None:
        """Report basic VM metrics (counts and status)."""
        self.check.gauge("vm.count", 1, hostname=vm_name, tags=vm_tags + self._infra_mode_tags())

        power_state = _normalize_tag_value(vm.get("powerState"))
        status_value = 0 if power_state == "on" else 1 if power_state == "paused" else 2
        self.check.gauge("vm.status", status_value, hostname=vm_name, tags=vm_tags)

        self._report_vm_capacity_metrics(vm, vm_name, vm_tags)

    def _extract_vm_capacity(self, vm: dict) -> tuple[int, int, int, int, int]:
        """Return (sockets, cores_per_socket, threads_per_core, vcpus_allocated, memory_bytes) for a VM."""
        num_sockets = int(vm.get("numSockets") or 0)
        num_cores_per_socket = int(vm.get("numCoresPerSocket") or 0)
        num_threads_per_core = int(vm.get("numThreadsPerCore") or 0)
        memory_bytes = int(vm.get("memorySizeBytes") or 0)
        return num_sockets, num_cores_per_socket, num_threads_per_core, num_sockets * num_cores_per_socket, memory_bytes

    def _extract_vm_disk_capacity_bytes(self, vm: dict) -> int:
        """Sum allocated disk capacity across the VM's attached disks (config-sourced)."""
        return sum(
            int(get_nested(d, "backingInfo/diskSizeBytes") or 0) for d in vm.get("disks") or [] if isinstance(d, dict)
        )

    def _report_vm_capacity_metrics(self, vm: dict, vm_name: str, vm_tags: list[str]) -> None:
        """Report VM capacity metrics (CPU, memory, and disk allocation)."""
        num_sockets, num_cores_per_socket, num_threads_per_core, vcpus_allocated, memory_bytes = (
            self._extract_vm_capacity(vm)
        )

        self.check.gauge("vm.cpu.sockets", num_sockets, hostname=vm_name, tags=vm_tags)
        self.check.gauge("vm.cpu.cores_per_socket", num_cores_per_socket, hostname=vm_name, tags=vm_tags)
        self.check.gauge("vm.cpu.threads_per_core", num_threads_per_core, hostname=vm_name, tags=vm_tags)
        self.check.gauge("vm.cpu.vcpus_allocated", vcpus_allocated, hostname=vm_name, tags=vm_tags)
        self.check.gauge("vm.memory.allocated_bytes", memory_bytes, hostname=vm_name, tags=vm_tags)
        self.check.gauge(
            "vm.disk_capacity_bytes", self._extract_vm_disk_capacity_bytes(vm), hostname=vm_name, tags=vm_tags
        )

    def _report_cluster_basic_metrics(self, cluster: dict, cluster_tags: list[str]) -> None:
        """Report basic cluster metrics (counts)."""
        nbr_nodes = int(get_nested(cluster, "nodes/numberOfNodes") or 0)
        vm_count = int(cluster.get("vmCount") or 0)
        inefficient_vm_count = int(cluster.get("inefficientVmCount") or 0)

        self.check.gauge("cluster.count", 1, tags=cluster_tags)
        self.check.gauge("cluster.nbr_nodes", nbr_nodes, tags=cluster_tags)
        self.check.gauge("cluster.vm.count", vm_count, tags=cluster_tags)
        self.check.gauge("cluster.vm.inefficient_count", inefficient_vm_count, tags=cluster_tags)

    def _report_cluster_capacity_metrics(self, hosts: list[dict], cluster_id: str, cluster_tags: list[str]) -> None:
        """Aggregate host and VM capacity for the cluster and report metrics."""
        self._cluster_capacity.reset()
        exclude_filtered = self.check.config.exclude_filtered_resources_from_cluster_capacity

        host_ids = set()
        for host in hosts:
            host_id = host.get("extId")
            if not host_id:
                continue
            host_ids.add(host_id)
            if exclude_filtered and not should_collect_resource(
                "host", host, self.check.resource_filters, self.check.log
            ):
                continue
            cores, threads, memory = self._extract_host_capacity(host)
            self._cluster_capacity.add_host(cores, threads, memory)

        for key, vms in self._vms_by_host.items():
            if key and key not in host_ids:
                continue
            for vm in vms:
                if not key and get_nested(vm, "cluster/extId") != cluster_id:
                    continue
                if exclude_filtered and not self._should_collect_vm(vm):
                    continue
                _, _, _, vcpus, memory = self._extract_vm_capacity(vm)
                self._cluster_capacity.add_vm(vcpus, memory)

        cap = self._cluster_capacity
        self.check.gauge("cluster.cpu.total_cores", cap.total_cores, tags=cluster_tags)
        self.check.gauge("cluster.cpu.total_threads", cap.total_threads, tags=cluster_tags)
        self.check.gauge("cluster.memory.total_bytes", cap.total_memory_bytes, tags=cluster_tags)
        self.check.gauge("cluster.cpu.vcpus_allocated", cap.vcpus_allocated, tags=cluster_tags)
        self.check.gauge("cluster.memory.allocated_bytes", cap.memory_allocated_bytes, tags=cluster_tags)

    def _report_stats(
        self,
        entity_name: str,
        stats: dict | list,
        metrics_map: dict[str, str],
        tags: list[str],
        hostname: str | None = None,
        extra_tags_by_key: dict[str, list[str]] | None = None,
    ) -> None:
        """Submit stats metrics; ``extra_tags_by_key`` scopes extra tags to specific keys."""
        if not stats:
            self.check.log.warning("No stats returned for %s", entity_name)
            return

        is_list = isinstance(stats, list)
        extra_tags_by_key = extra_tags_by_key or {}

        for key, metric_name in metrics_map.items():
            entries = stats if is_list else stats.get(key, [])
            value_field = key if is_list else "value"
            metric_tags = tags + extra_tags_by_key.get(key, [])
            for entry in entries:
                value = get_nested(entry, value_field)
                if value is not None:
                    self.check.gauge(metric_name, value, hostname=hostname, tags=metric_tags)

    def _report_cluster_stats(self, cluster_name: str, cluster_id: str, cluster_tags: list[str]) -> None:
        """Report time-series stats for a cluster."""
        stats = self._get_stats(f"api/clustermgmt/v4.0/stats/clusters/{cluster_id}")
        self._report_stats(
            f"[{self._pc_label}][{cluster_name}] Cluster",
            stats,
            CLUSTER_STATS_METRICS,
            cluster_tags,
        )

    def _report_vm_stats(
        self, vm_id: str, vm_name: str, vm_tags: list[str], vm_stats_dict: dict, cluster_name: str
    ) -> None:
        """Report time-series stats for a VM."""
        stats = vm_stats_dict.get(vm_id)
        if stats:
            self._report_stats(
                f"[{self._pc_label}][{cluster_name}] VM {vm_name}",
                stats,
                VM_STATS_METRICS,
                vm_tags,
                hostname=vm_name,
            )

    def _process_hosts(
        self,
        hosts: list[dict],
        cluster_id: str,
        cluster_tags: list[str],
        cluster_vm_stats_dict: dict[str, list[dict]],
        cluster_name: str,
    ) -> None:
        """Report metrics for all hosts and their VMs in a cluster."""
        self.check.log.info("[%s][%s] Processing %d hosts", self._pc_label, cluster_name, len(hosts))

        hosts_before, vms_before = self.host_count, self.vm_count
        for host in hosts:
            self._process_single_host(host, cluster_id, cluster_tags, cluster_vm_stats_dict, cluster_name)

        self.check.log.info(
            "[%s][%s] Processed %d hosts and %d VMs",
            self._pc_label,
            cluster_name,
            self.host_count - hosts_before,
            self.vm_count - vms_before,
        )

    def _process_single_host(
        self,
        host: dict,
        cluster_id: str,
        cluster_tags: list[str],
        cluster_vm_stats_dict: dict[str, list[dict]],
        cluster_name: str,
    ) -> None:
        """Process a single host and its VMs."""
        host_id = host.get("extId")
        host_name = host.get("hostName")

        if not host_id:
            self.check.log.warning("[%s][%s] Host %s has no extId, skipping", self._pc_label, cluster_name, host_name)
            return

        skip_host_metrics = False
        if not host_name:
            self.check.log.warning(
                "[%s][%s] Host %s has no hostName, skipping host metrics",
                self._pc_label,
                cluster_name,
                host_id,
            )
            skip_host_metrics = True

        if not should_collect_resource("host", host, self.check.resource_filters, self.check.log):
            return

        if not skip_host_metrics:
            self.host_count += 1
            self.host_names[host_id] = host_name

            display_hostname = self._transform_hostname(host_name)

            host_tags = cluster_tags + self._extract_host_tags(host)
            self.check.gauge("host.count", 1, hostname=display_hostname, tags=host_tags + self._infra_mode_tags())
            self._report_host_status_metrics(host, display_hostname, host_tags)
            self._set_external_tags_for_host(display_hostname, host_tags)
            self._report_host_capacity_metrics(host, display_hostname, host_tags)

            try:
                stats = self._get_stats(f"api/clustermgmt/v4.0/stats/clusters/{cluster_id}/hosts/{host_id}")
                if stats:
                    self._report_stats(
                        f"[{self._pc_label}][{cluster_name}] Host {host_name}",
                        stats,
                        HOST_STATS_METRICS,
                        host_tags,
                        hostname=display_hostname,
                        extra_tags_by_key=self._get_disk_status_storage_tags(host_id),
                    )
            except Exception:
                self.check.log.exception(
                    "[%s][%s] Failed to fetch stats for host %s", self._pc_label, cluster_name, display_hostname
                )

        host_label = host_name or host_id
        try:
            vms = self._get_vms_for_host(host_id)
        except Exception:
            self.check.log.exception(
                "[%s][%s] Failed to list VMs for host %s", self._pc_label, cluster_name, host_label
            )
            return

        self.check.log.debug("[%s][%s] Host %s has %d VMs", self._pc_label, cluster_name, host_label, len(vms))
        for vm in vms:
            if self._process_vm(vm, cluster_vm_stats_dict, cluster_name):
                self.vm_count += 1

    def _extract_host_capacity(self, host: dict) -> tuple[int, int, int]:
        """Return (cpu_cores, cpu_threads, memory_bytes) for a host."""
        return (
            int(host.get("numberOfCpuCores") or 0),
            int(host.get("numberOfCpuThreads") or 0),
            int(host.get("memorySizeBytes") or 0),
        )

    def _report_host_capacity_metrics(self, host: dict, hostname: str, host_tags: list[str]) -> None:
        """Report host capacity metrics (CPU sockets, cores, threads, memory)."""
        cpu_sockets = int(host.get("numberOfCpuSockets") or 0)
        cpu_cores, cpu_threads, memory_bytes = self._extract_host_capacity(host)

        self.check.gauge("host.cpu.sockets", cpu_sockets, hostname=hostname, tags=host_tags)
        self.check.gauge("host.cpu.cores", cpu_cores, hostname=hostname, tags=host_tags)
        self.check.gauge("host.cpu.threads", cpu_threads, hostname=hostname, tags=host_tags)
        self.check.gauge("host.memory.bytes", memory_bytes, hostname=hostname, tags=host_tags)

    def _report_host_status_metrics(self, host: dict, hostname: str, host_tags: list[str]) -> None:
        """Report host node status as a gauge (0=OK, 1=WARNING, 2=CRITICAL/UNKNOWN)."""
        node_status_ok = {"normal", "new_node", "preprotected"}
        node_status_warning = {"to_be_preprotected", "to_be_removed", "ok_to_be_removed"}

        node_status = _normalize_tag_value(host.get("nodeStatus"))

        if node_status in node_status_ok:
            status_value = 0
        elif node_status in node_status_warning:
            status_value = 1
        else:
            status_value = 2

        status_tags = host_tags + [f"ntnx_node_status:{node_status}"]
        self.check.gauge("host.status", status_value, hostname=hostname, tags=status_tags)

    def _extract_host_tags(self, host: dict) -> list[str]:
        """Extract tags from a host object."""
        host_id = host.get("extId")
        host_name = host.get("hostName")
        host_type = _normalize_tag_value(host.get("hostType"))
        maintenance_state = _normalize_tag_value(host.get("maintenanceState"))
        hypervisor_name = get_nested(host, "hypervisor/fullName")
        hypervisor_type = _normalize_tag_value(get_nested(host, "hypervisor/type"))
        connection_state = _normalize_tag_value(get_nested(host, "hypervisor/acropolisConnectionState"))

        tags = []
        tags.append("ntnx_type:host")
        if self.check.config.collect_resource_ids_as_tags and host_id:
            tags.append(f"ntnx_host_id:{host_id}")
        if host_name:
            tags.append(f"ntnx_host_name:{host_name}")
        tags.append(f"ntnx_host_type:{host_type}")
        tags.append(f"ntnx_maintenance_state:{maintenance_state}")
        if hypervisor_name:
            tags.append(f"ntnx_hypervisor_name:{hypervisor_name}")
        tags.append(f"ntnx_hypervisor_type:{hypervisor_type}")
        tags.append(f"ntnx_connection_state:{connection_state}")
        tags.extend(self.check.extract_category_tags(host))

        return tags

    def _extract_cluster_tags(self, cluster: dict) -> list[str]:
        """Extract tags from a cluster object."""
        cluster_id = cluster.get("extId")
        cluster_name = cluster.get("name")
        operation_mode = _normalize_tag_value(get_nested(cluster, "config/operationMode"))

        tags = []
        if self.check.config.collect_resource_ids_as_tags and cluster_id:
            tags.append(f"ntnx_cluster_id:{cluster_id}")
        if cluster_name:
            tags.append(f"ntnx_cluster_name:{cluster_name}")
        tags.append(f"ntnx_operation_mode:{operation_mode}")
        tags.extend(self.check.extract_category_tags(cluster))

        return tags

    def _extract_vm_tags(self, vm: dict) -> list[str]:
        """Extract tags from a VM object."""
        vm_name = vm.get("name")
        host_id = get_nested(vm, "host/extId")
        cluster_id = get_nested(vm, "cluster/extId")
        is_agent_vm = is_affirmative(vm.get("isAgentVm"))
        power_state = _normalize_tag_value(vm.get("powerState"))

        collect_ids = self.check.config.collect_resource_ids_as_tags

        tags = []
        tags.append("ntnx_type:vm")
        if collect_ids and (vm_id := vm.get("extId")):
            tags.append(f"ntnx_vm_id:{vm_id}")
        if vm_name:
            tags.append(f"ntnx_vm_name:{vm_name}")
        tags.extend(self.check.extract_category_tags(vm))
        if collect_ids and host_id:
            tags.append(f"ntnx_host_id:{host_id}")
        if host_id and host_id in self.host_names:
            tags.append(f"ntnx_host_name:{self.host_names[host_id]}")
        if collect_ids and cluster_id:
            tags.append(f"ntnx_cluster_id:{cluster_id}")
        if cluster_id and cluster_id in self.cluster_names:
            tags.append(f"ntnx_cluster_name:{self.cluster_names[cluster_id]}")
        tags.append(f"ntnx_is_agent_vm:{is_agent_vm}")
        tags.append(f"ntnx_power_state:{power_state}")

        return tags

    def _is_excluded_host_tag(self, tag: str) -> bool:
        """Whether `excluded_host_tags` lists the tag's key, either as submitted or as Datadog shows it."""
        key = tag.split(":", 1)[0]
        if key.lower() in self._excluded_host_tags:
            return True
        # With `disable_generic_tags`, the base check renames keys such as `env` to `nutanix_env` on submission, and
        # users copy the renamed key from Datadog.
        return self.check.disable_generic_tags and self.check.degeneralise_tag(key).lower() in self._excluded_host_tags

    def _set_external_tags_for_host(self, hostname: str, tags: list[str]) -> None:
        """Set or update external tags for a host, leaving out tag keys listed in `excluded_host_tags`."""
        if self._excluded_host_tags:
            tags = [tag for tag in tags if not self._is_excluded_host_tag(tag)]
        for i, entry in enumerate(self.external_tags):
            if entry[0] == hostname:
                self.external_tags[i] = (hostname, {self.check.__NAMESPACE__: tags})
                return

        self.external_tags.append((hostname, {self.check.__NAMESPACE__: tags}))

    def _infra_mode_tags(self) -> list[str]:
        """Return the ``infra_mode`` tag list for host-bearing count metrics.

        In ``basic`` infrastructure mode this signals the backend that these hosts should
        not be billed as full infrastructure hosts. Empty in the default ``full`` mode.
        """
        infra_mode = self.check.config.infrastructure_mode
        if infra_mode and infra_mode != 'full':
            return [f'infra_mode:{infra_mode}']
        return []

    def _transform_hostname(self, hostname: str | None) -> str | None:
        """Apply hostname_transform config to a hostname."""
        if not hostname:
            return hostname
        transform = self.check.config.hostname_transform
        if transform == 'upper':
            return hostname.upper()
        if transform == 'lower':
            return hostname.lower()
        return hostname

    def _should_collect_vm(self, vm: dict) -> bool:
        """Check if a VM should be collected based on power state and resource filters."""
        has_power_state_filter = any(
            f['resource'] == 'vm' and f['property'] == 'powerState' for f in self.check.resource_filters
        )
        if not has_power_state_filter and vm.get("powerState") != "ON":
            return False
        if not should_collect_resource("vm", vm, self.check.resource_filters, self.check.log):
            return False
        return True

    def _get_vms_for_host(self, host_id: str) -> list[dict]:
        """Return VMs for a host from the cache, fetching on first access in non-batch mode."""
        if host_id not in self._vms_by_host:
            self._vms_by_host[host_id] = self._list_vms(host_id)
        return self._vms_by_host[host_id]

    def get_vm_cluster_id(self, vm_id: str | None) -> str | None:
        """Return the cluster extId of a VM listed during this run's collection, if any.

        With `resolve_unknown_vm_clusters`, a VM missing from the listing is fetched by ID once per run.
        """
        if self._vm_clusters is None:
            self._vm_clusters = {
                vm["extId"]: cluster_id
                for vms in self._vms_by_host.values()
                for vm in vms
                if vm.get("extId") and (cluster_id := get_nested(vm, "cluster/extId"))
            }
        if vm_id and vm_id not in self._vm_clusters and self.check.config.resolve_unknown_vm_clusters:
            self._vm_clusters[vm_id] = self._fetch_vm_cluster_id(vm_id)
        return self._vm_clusters.get(vm_id)

    def _fetch_vm_cluster_id(self, vm_id: str) -> str | None:
        try:
            vm = self.check._get_request_data(f"api/vmm/v4.0/ahv/config/vms/{vm_id}")
        except Exception as e:
            self.check.log.warning("[%s] Could not look up VM %s to resolve its cluster: %s", self._pc_label, vm_id, e)
            return None
        return get_nested(vm, "cluster/extId")

    def _build_vms_by_host_cache(self) -> None:
        """Fetch all VMs and group them by host. Hostless VMs are stored under the "" key."""
        for vm in self._list_vms():
            host_id = get_nested(vm, "host/extId") or ""
            self._vms_by_host.setdefault(host_id, []).append(vm)

    def _list_clusters(self) -> list[dict]:
        """Fetch all clusters from Prism Central."""
        return self.check._get_paginated_request_data("api/clustermgmt/v4.0/config/clusters")

    def _list_categories(self) -> list[dict]:
        """Fetch all categories from Prism Central."""
        return self.check._get_paginated_request_data("api/prism/v4.0/config/categories")

    def _list_vms(self, host_id: str | None = None) -> list[dict]:
        """Fetch VMs from Prism Central, optionally filtered by host."""
        params = {"$filter": f"host/extId eq '{host_id}'"} if host_id else None
        return self.check._get_paginated_request_data("api/vmm/v4.0/ahv/config/vms", params=params)

    def _list_hosts_by_cluster(self, cluster_id: str) -> list[dict]:
        """Fetch all hosts for a specific cluster."""
        return self.check._get_paginated_request_data(f"api/clustermgmt/v4.0/config/clusters/{cluster_id}/hosts")

    def _list_all_disks(self) -> list[dict]:
        """Fetch all disks across all clusters from Prism Central."""
        return self.check._get_paginated_request_data("api/clustermgmt/v4.0/config/disks")

    def _build_disks_by_host_cache(self) -> None:
        """Fetch all disks once per run and group them by node extId."""
        for disk in self._list_all_disks():
            if not isinstance(disk, dict):
                continue
            if node_id := disk.get("nodeExtId"):
                self._disks_by_host.setdefault(node_id, []).append(disk)

    def _aggregate_disk_status(self, disks: list[dict]) -> str:
        """Return the worst disk status across ``disks``: degraded > normal > $unknown."""
        statuses = {_normalize_tag_value(d.get("status")) for d in disks if d.get("status")}
        if statuses & DEGRADED_DISK_STATUSES:
            return "degraded"
        if "normal" in statuses:
            return "normal"
        return "$unknown"

    def _get_disk_status_storage_tags(self, host_id: str) -> dict[str, list[str]]:
        """Return per-key extra tags adding ``ntnx_disk_status`` on host storage_* metrics."""
        status = self._aggregate_disk_status(self._disks_by_host.get(host_id, []))
        disk_status_tag = f"ntnx_disk_status:{status}"
        return {key: [disk_status_tag] for key in HOST_STORAGE_STAT_KEYS}

    def _build_stats_params(self) -> dict[str, str | int]:
        """Build the common query parameters for stats API calls."""
        start_time, end_time = self.collection_time_window
        return {
            "$startTime": start_time,
            "$endTime": end_time,
            "$statType": "AVG",
            "$samplingInterval": int(self.check.config.min_collection_interval),
        }

    def _get_stats(self, endpoint: str) -> dict:
        """Fetch time-series stats for a cluster or host endpoint."""
        return self.check._get_request_data(endpoint, params=self._build_stats_params())

    def _get_vm_stats_by_cluster_id(self, cluster_id: str, cluster_name: str) -> dict[str, list[dict]]:
        """Fetch time-series stats for all VMs in a cluster."""
        params = self._build_stats_params()
        params["$filter"] = f"stats/cluster eq '{cluster_id}'"
        params["$select"] = "*"

        vm_stats_data = self.check._get_paginated_request_data("api/vmm/v4.0/ahv/stats/vms", params=params)

        vm_stats_dict = {}
        for vm_stat in vm_stats_data:
            vm_id = vm_stat.get("extId")
            stats = vm_stat.get("stats", [])
            if vm_id:
                vm_stats_dict[vm_id] = stats

        self.check.log.info(
            "[%s][%s] Retrieved %d VM stats from API for cluster_id=%s",
            self._pc_label,
            cluster_name,
            len(vm_stats_dict),
            cluster_id,
        )
        return vm_stats_dict

    def init_collection_time_window(self) -> None:
        """Calculate and set the collection time window for this check run."""
        now = datetime.now(timezone.utc)
        end_time = now - timedelta(seconds=self.check.config.min_collection_interval)
        start_time = end_time - timedelta(seconds=self.check.config.min_collection_interval)
        self.collection_time_window = start_time.isoformat(), end_time.isoformat()
