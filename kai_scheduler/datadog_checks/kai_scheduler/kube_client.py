# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from datadog_checks.base.utils.kube_client import KubernetesClient

REQUEST_TIMEOUT = 10


class KubernetesAPIClient:
    def __init__(self, kube_config_dict: BaseModel | Mapping[str, Any] | None = None):
        if isinstance(kube_config_dict, BaseModel):
            # Omitted kubeconfig keys must stay omitted for credential precedence.
            kube_config_dict = kube_config_dict.model_dump(by_alias=True, exclude_unset=True)
        self.api_client = KubernetesClient(kubeconfig=kube_config_dict, timeout=REQUEST_TIMEOUT)

    def list_podgroups(self) -> list[dict]:
        return self.api_client.list('podgroups', group='scheduling.run.ai', version='v2alpha2')

    def list_evict_events(self, namespace: str) -> list[dict]:
        """Return the `Evict` Kubernetes events that the KAI scheduler recorded on the PodGroups of a namespace."""
        return self.api_client.list(
            'events', namespace=namespace, field_selector='involvedObject.kind=PodGroup,reason=Evict'
        )
