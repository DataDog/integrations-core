# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from collections import ChainMap
from pathlib import Path
from typing import TYPE_CHECKING

from datadog_checks.base import OpenMetricsBaseCheckV2
from datadog_checks.base.checks.openmetrics.v2.metrics import DEFAULT_GO_METRICS
from datadog_checks.base.checks.openmetrics.v2.metrics_mapping import MetricsMapping
from datadog_checks.base.checks.openmetrics.v2.scraper import OpenMetricsScraper

from .config_models import ConfigMixin

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from prometheus_client.metrics_core import Metric

    from datadog_checks.base.types import InstanceType

WORKQUEUE_METRIC_PREFIX = 'workqueue_'
MANAGED_RESOURCE_METRIC_PREFIX = 'crossplane_managed_resource_'
UPJET_METRIC_PREFIX = 'upjet_'
GVK_KIND_SEPARATOR = ', Kind='
# (metric family prefix, label, new name): generic labels whose meaning depends on the family.
FAMILY_LABEL_RENAMES = (
    ('engine_watches_', 'type', 'watch_type'),
    ('upjet_terraform_running_processes', 'type', 'process_type'),
    ('go_info', 'version', 'go_version'),
)
# `grpc_target` duplicates the function name. `function_package` stays: it carries the package version, and
# Crossplane keeps serving the old version's counters after an upgrade, so dropping it would merge two counters.
DEFAULT_EXCLUDE_LABELS = ['grpc_target']


def normalize_workqueue_labels(labels: dict[str, str]) -> None:
    """Drop `name` when it duplicates `controller`, otherwise promote it to `controller` (Upjet)."""
    if 'name' not in labels:
        return
    if 'controller' in labels:
        del labels['name']
    else:
        labels['controller'] = labels.pop('name')


def split_gvk_label(labels: dict[str, str]) -> None:
    """Split `gvk` (Kubernetes' `<group>/<version>, Kind=<Kind>`) into `api_version` and `kind`."""
    gvk = labels.get('gvk')
    if gvk is None:
        return
    api_version, sep, kind = gvk.partition(GVK_KIND_SEPARATOR)
    if not sep:
        # Unexpected format: keep the original tag rather than lose it.
        return
    del labels['gvk']
    labels['api_version'] = api_version
    labels['kind'] = kind


def build_upjet_api_version(labels: dict[str, str]) -> None:
    """Replace Upjet's `version` with `api_version` (`<group>/<version>`), matching the split `gvk`."""
    version = labels.pop('version', None)
    if version is None:
        return
    group = labels.get('group')
    labels['api_version'] = f'{group}/{version}' if group else version


def rename_family_labels(metric_name: str, labels: dict[str, str]) -> None:
    for prefix, label, new_name in FAMILY_LABEL_RENAMES:
        if metric_name.startswith(prefix) and label in labels:
            labels[new_name] = labels.pop(label)


class CrossplaneScraper(OpenMetricsScraper):
    """Applies per-family label fixes that a scraper-wide `rename_labels`/`exclude_labels` can't express."""

    def yield_metrics(self, runtime_data: dict) -> Iterator[Metric]:
        for metric in super().yield_metrics(runtime_data):
            is_workqueue = metric.name.startswith(WORKQUEUE_METRIC_PREFIX)
            is_managed_resource = metric.name.startswith(MANAGED_RESOURCE_METRIC_PREFIX)
            is_upjet = metric.name.startswith(UPJET_METRIC_PREFIX)
            for sample in metric.samples:
                if is_workqueue:
                    normalize_workqueue_labels(sample.labels)
                elif is_managed_resource:
                    split_gvk_label(sample.labels)
                elif is_upjet:
                    build_upjet_api_version(sample.labels)
                rename_family_labels(metric.name, sample.labels)
            yield metric


class CrossplaneCheck(OpenMetricsBaseCheckV2, ConfigMixin):
    """
    Scrapes the Prometheus/OpenMetrics endpoint exposed by Crossplane core or by a provider pod.

    The same combined set of metric mappings is loaded for every instance: only the metric families
    actually present in a given endpoint's response are ever transformed and submitted, so one check
    class serves core, provider, and Upjet-provider endpoints alike.
    """

    __NAMESPACE__ = 'crossplane'
    AGNOSTIC_HTTP_CLIENT = True
    DEFAULT_METRIC_LIMIT = 0

    METRICS_MAP = (
        MetricsMapping(Path('metrics/core.yaml')),
        MetricsMapping(Path('metrics/provider.yaml')),
        MetricsMapping(Path('metrics/upjet.yaml')),
    )

    def get_default_config(self) -> dict:
        return {
            'metrics': [DEFAULT_GO_METRICS],
            # Reserved Datadog tag keys and overly generic label names are renamed so they keep their
            # meaning and do not collide with the Agent's own tags.
            'rename_labels': {
                'host': 'apiserver_host',  # Kubernetes API server host called by the client, not the Agent host
                'service': 'cloud_service',  # the cloud service an Upjet provider calls, not a Datadog `service`
            },
        }

    def create_scraper(self, config: InstanceType) -> CrossplaneScraper:
        return CrossplaneScraper(self, self.get_config_with_defaults(config))

    def get_config_with_defaults(self, config: InstanceType) -> Mapping:
        config = super().get_config_with_defaults(config)

        exclude_metrics = list(config.get('exclude_metrics') or [])
        if not self.config.collect_go_runtime_metrics:
            exclude_metrics.append('^go_')
        if not self.config.collect_process_metrics:
            exclude_metrics.append('^process_')
        if not self.config.collect_kubernetes_client_metrics:
            exclude_metrics.extend(
                [
                    '^rest_client_',
                    '^controller_runtime_webhook_',
                    '^controller_runtime_conversion_webhook_',
                    '^certwatcher_',
                ]
            )

        exclude_labels = list(dict.fromkeys([*DEFAULT_EXCLUDE_LABELS, *(config.get('exclude_labels') or [])]))

        return ChainMap({'exclude_metrics': exclude_metrics, 'exclude_labels': exclude_labels}, config)
