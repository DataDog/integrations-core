# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from collections import ChainMap
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from datadog_checks.base import OpenMetricsBaseCheckV2, is_affirmative
from datadog_checks.base.checks.openmetrics.v2.metrics_mapping import MetricsMapping
from datadog_checks.base.checks.openmetrics.v2.scraper import OpenMetricsScraper

if TYPE_CHECKING:
    from collections.abc import Mapping

    from datadog_checks.base.types import InstanceType

WORKQUEUE_METRIC_PREFIX = 'workqueue_'
UPJET_METRIC_PREFIX = 'upjet_'
GO_INFO_METRIC = 'go_info'
# `function_package` splits series on every function upgrade; `grpc_target` duplicates the function name.
DEFAULT_EXCLUDE_LABELS = ['function_package', 'grpc_target']


def normalize_workqueue_labels(labels: dict[str, str]) -> None:
    """Drop `name` when it duplicates `controller`, otherwise promote it to `controller` (Upjet)."""
    if 'name' not in labels:
        return
    if 'controller' in labels:
        del labels['name']
    else:
        labels['controller'] = labels.pop('name')


def rename_version_label(labels: dict[str, str], new_name: str) -> None:
    """Rename the reserved `version` label to what it means in this family."""
    if 'version' in labels:
        labels[new_name] = labels.pop('version')


class CrossplaneScraper(OpenMetricsScraper):
    """Applies per-family label fixes that a scraper-wide `rename_labels`/`exclude_labels` can't express."""

    def yield_metrics(self, runtime_data):
        for metric in super().yield_metrics(runtime_data):
            if metric.name.startswith(WORKQUEUE_METRIC_PREFIX):
                normalize = normalize_workqueue_labels
            elif metric.name.startswith(UPJET_METRIC_PREFIX):
                normalize = partial(rename_version_label, new_name='resource_version')
            elif metric.name == GO_INFO_METRIC:
                normalize = partial(rename_version_label, new_name='go_version')
            else:
                normalize = None
            if normalize:
                for sample in metric.samples:
                    normalize(sample.labels)
            yield metric


class CrossplaneCheck(OpenMetricsBaseCheckV2):
    """
    Scrapes the Prometheus/OpenMetrics endpoint exposed by Crossplane core or by a provider pod.

    The same combined set of metric mappings is loaded for every instance: only the metric families
    actually present in a given endpoint's response are ever transformed and submitted, so one check
    class serves core, provider, and Upjet-provider endpoints alike.
    """

    __NAMESPACE__ = 'crossplane'
    DEFAULT_METRIC_LIMIT = 0

    METRICS_MAP = (
        MetricsMapping(Path('metrics/core.yaml')),
        MetricsMapping(Path('metrics/provider.yaml')),
        MetricsMapping(Path('metrics/upjet.yaml')),
    )

    def get_default_config(self) -> dict:
        return {
            # Reserved Datadog tag keys and overly generic label names are renamed so they keep their
            # meaning and do not collide with the Agent's own tags.
            'rename_labels': {
                'host': 'apiserver_host',  # Kubernetes API server host called by the client, not the Agent host
                'service': 'cloud_service',  # the cloud service an Upjet provider calls, not a Datadog `service`
                'type': 'watch_type',  # the kind of object a controller watch was started for
            },
        }

    def create_scraper(self, config: InstanceType) -> CrossplaneScraper:
        return CrossplaneScraper(self, self.get_config_with_defaults(config))

    def get_config_with_defaults(self, config: InstanceType) -> Mapping:
        config = super().get_config_with_defaults(config)

        exclude_metrics = list(config.get('exclude_metrics') or [])
        if not is_affirmative(config.get('collect_go_runtime_metrics', False)):
            exclude_metrics.append('^go_')
        if not is_affirmative(config.get('collect_process_metrics', False)):
            exclude_metrics.append('^process_')
        if not is_affirmative(config.get('collect_kubernetes_client_metrics', True)):
            exclude_metrics.extend(['^rest_client_', '^controller_runtime_webhook_', '^certwatcher_'])

        exclude_labels = list(dict.fromkeys([*DEFAULT_EXCLUDE_LABELS, *(config.get('exclude_labels') or [])]))

        return ChainMap({'exclude_metrics': exclude_metrics, 'exclude_labels': exclude_labels}, config)
