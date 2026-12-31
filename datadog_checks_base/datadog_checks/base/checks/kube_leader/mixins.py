# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from typing import TYPE_CHECKING

from datadog_checks.base.agent import datadog_agent
from datadog_checks.base.checks import AgentCheck
from datadog_checks.base.utils.http_exceptions import HTTPClientStatusError

from .record import ElectionRecord, ElectionRecordAnnotation, ElectionRecordLease

if TYPE_CHECKING:
    from datadog_checks.base.utils.kube_client import KubernetesClient

# Known names of the leader election annotation,
# will be tried in the order of the list
ELECTION_ANNOTATION_NAMES = ["control-plane.alpha.kubernetes.io/leader"]

K8S_REQUEST_TIMEOUT = 30


class KubeLeaderElectionMixin(object):
    """
    This mixin uses the facilities of the AgentCheck class
    """

    def check_election_status(self, config):
        """
        Retrieves the leader-election annotation from a given object, and
        submits metrics and a service check.

        An integration warning is sent if the object is not retrievable,
        or no record is found. Monitors on the service-check should have
        no-data alerts enabled to account for this.

        The config object requires the following fields:
            namespace (prefix for the metrics and check)
            record_kind (leases, endpoints or configmap)
            record_name
            record_namespace
            tags (optional)

        It reads the following agent configuration:
            kubernetes_kubeconfig_path: default is to use in-cluster config
        """
        try:
            record = self._get_record(
                config.get("record_kind", ""), config.get("record_name", ""), config.get("record_namespace", "")
            )
            self._report_status(config, record)
        except Exception as e:
            self.warning("Cannot retrieve leader election record %s: %s", config.get("record_name", ""), e)

    @staticmethod
    def _get_record(kind: str, name: str, namespace: str) -> ElectionRecord:
        # Checks that don't monitor leader election don't need to load the Kubernetes client.
        from datadog_checks.base.utils.kube_client import KubernetesClient

        kubeconfig_path = datadog_agent.get_config('kubernetes_kubeconfig_path')
        with KubernetesClient(kubeconfig_path=kubeconfig_path or None, timeout=K8S_REQUEST_TIMEOUT) as client:
            if kind.lower() in ('auto', 'lease', 'leases'):
                try:
                    obj = client.read('leases', name, namespace=namespace, group='coordination.k8s.io')
                except HTTPClientStatusError:
                    if kind.lower() != 'auto':
                        raise
                    kind = 'endpoints'
                else:
                    return ElectionRecordLease(obj)

            return KubeLeaderElectionMixin._get_record_from_annotation(client, kind, name, namespace)

    @staticmethod
    def _get_record_from_annotation(
        client: KubernetesClient, kind: str, name: str, namespace: str
    ) -> ElectionRecordAnnotation:
        if kind.lower() in ["endpoints", "endpoint", "ep"]:
            resource = 'endpoints'
        elif kind.lower() in ["configmap", "cm"]:
            resource = 'configmaps'
        else:
            raise ValueError("Unknown kind {}".format(kind))

        obj = client.read(resource, name, namespace=namespace)
        if not obj:
            raise ValueError("Empty input object")

        metadata = obj.get('metadata')
        if not isinstance(metadata, dict):
            raise ValueError("Invalid input object type")
        annotations = metadata.get('annotations') or {}

        for annotation in ELECTION_ANNOTATION_NAMES:
            if annotation in annotations:
                return ElectionRecordAnnotation(kind, annotations[annotation])

        # Could not find annotation
        raise ValueError("Object has no leader election annotation")

    def _report_status(self, config, record):
        # Compute prefix for gauges and service check
        prefix = config.get("namespace") + ".leader_election"

        # Compute tags for gauges and service check
        tags = []
        for k, v in {
            "record_kind": record.kind,
            "record_name": config.get("record_name"),
            "record_namespace": config.get("record_namespace"),
        }.items():
            if v is not None:
                tags.append("{}:{}".format(k, v))
        tags += config.get("tags", [])

        # Sanity check on the record
        valid, reason = record.validate()
        if not valid:
            self.service_check(prefix + ".status", AgentCheck.CRITICAL, tags=tags, message=reason)
            return  # Stop here

        # Report metrics
        self.monotonic_count(prefix + ".transitions", record.transitions, tags)
        self.gauge(prefix + ".lease_duration", record.lease_duration, tags)

        leader_status = AgentCheck.OK
        message = record.summary
        if record.seconds_until_renew + record.lease_duration < 0:
            leader_status = AgentCheck.CRITICAL
        if leader_status is AgentCheck.OK:
            message = None
        self.service_check(prefix + ".status", leader_status, tags=tags, message=message)
