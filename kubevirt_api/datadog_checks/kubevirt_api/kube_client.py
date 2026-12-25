# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from collections.abc import Mapping
from logging import Logger
from typing import Any

from datadog_checks.base.utils.kube_client import KubernetesClient


class KubernetesAPIClient:
    def __init__(self, log: Logger | None = None, kube_config_dict: Mapping[str, Any] | None = None):
        if log:
            if kube_config_dict:
                log.debug('Using kube_config_dict to configure the Kubernetes client')
            else:
                log.debug('Using in-cluster configuration for the Kubernetes client')
        # Preserve the SDK default of no request timeout.
        self.api_client = KubernetesClient(kubeconfig=kube_config_dict, timeout=None)

    def reset_exec_credentials(self) -> None:
        # The SDK ran exec plugins on each poll. Base 40.0.0 has no public cache reset; keep the
        # separate legacy provider state intact so rotated inline credentials survive across polls.
        self.api_client._exec_cached = None

    def get_vms(self, namespace: str | None = None) -> list[dict]:
        return self.api_client.list('virtualmachines', group='kubevirt.io', namespace=namespace or None)

    def get_vmis(self, namespace: str | None = None) -> list[dict]:
        return self.api_client.list('virtualmachineinstances', group='kubevirt.io', namespace=namespace or None)

    def close(self) -> None:
        self.api_client.close()
