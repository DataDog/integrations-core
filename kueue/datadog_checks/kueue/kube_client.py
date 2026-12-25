# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from collections.abc import Mapping
from logging import Logger
from typing import Any

from pydantic import BaseModel

from datadog_checks.base.utils.http_exceptions import HTTPClientStatusError
from datadog_checks.base.utils.kube_client import KubernetesClient


class KubernetesAPIClient:
    def __init__(self, log: Logger | None = None, kube_config_dict: BaseModel | Mapping[str, Any] | None = None):
        if isinstance(kube_config_dict, BaseModel):
            # Omitted kubeconfig keys must stay omitted for credential precedence.
            kube_config_dict = kube_config_dict.model_dump(by_alias=True, exclude_unset=True)
        if not kube_config_dict and log:
            log.debug('Using in-cluster configuration for the Kubernetes client')
        # Preserve the SDK default of no request timeout.
        self.api_client = KubernetesClient(kubeconfig=kube_config_dict, timeout=None)

    def list_workloads(self, namespace: str | None = None) -> list[dict]:
        try:
            return self.list_workloads_for_version('v1beta2', namespace)
        except HTTPClientStatusError as e:
            if e.response is None or e.response.status_code != 404:
                raise
            return self.list_workloads_for_version('v1beta1', namespace)

    def list_workloads_for_version(self, version: str, namespace: str | None) -> list[dict]:
        return self.api_client.list('workloads', group='kueue.x-k8s.io', version=version, namespace=namespace or None)
