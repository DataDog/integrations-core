# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from collections import ChainMap
from pathlib import Path
from typing import TYPE_CHECKING

from datadog_checks.base import OpenMetricsBaseCheckV2, is_affirmative
from datadog_checks.base.checks.openmetrics.v2.metrics_mapping import MetricsMapping
from datadog_checks.base.checks.openmetrics.v2.scraper import OpenMetricsScraper

if TYPE_CHECKING:
    from collections.abc import Mapping

    from datadog_checks.base.types import InstanceType

WORKQUEUE_METRIC_PREFIX = 'workqueue_'


class CrossplaneScraper(OpenMetricsScraper):
    """
    Normalizes the `workqueue_*` metrics' inconsistent `name` label across endpoints.

    Core's and provider's `workqueue_*` families carry both a `controller` and a `name` label
    with the same value (`name` is the unwanted duplicate dimension called out by the product
    requirements), but the Upjet endpoint's `workqueue_*` families carry only `name`, which holds
    the controller's identity and is their only grouping dimension. A single scraper-wide
    `rename_labels`/`exclude_labels` entry cannot tell these two shapes apart, so each
    `workqueue_*` sample is normalized here, before tagging: drop the redundant `name` label when
    `controller` is already present, otherwise promote `name` to `controller` so the mandatory
    per-controller backlog/stuck-controller use case keeps working on Upjet-based providers.
    """

    def yield_metrics(self, runtime_data):
        for metric in super().yield_metrics(runtime_data):
            if metric.name.startswith(WORKQUEUE_METRIC_PREFIX):
                for sample in metric.samples:
                    if 'name' in sample.labels:
                        if 'controller' in sample.labels:
                            del sample.labels['name']
                        else:
                            sample.labels['controller'] = sample.labels.pop('name')
            yield metric


class CrossplaneCheck(OpenMetricsBaseCheckV2):
    """
    Scrapes the Prometheus/OpenMetrics endpoint exposed by Crossplane core or by a provider pod.

    The same combined set of metric mappings is loaded for every instance: only the metric families
    actually present in a given endpoint's response are ever transformed and submitted, so one check
    class serves core, provider, and Upjet-provider endpoints alike.
    """

    # This will be the prefix of every metric the integration sends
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
                'version': 'resource_version',  # the managed resource's API version, not a Datadog `version`
                'type': 'watch_type',  # the kind of object a controller watch was started for
            },
            # These labels carry no information beyond what other tags on the same metric already give:
            # `function_package` includes the image tag (splits series on every function upgrade) and
            # `grpc_target` duplicates the function name. Workqueue's duplicate `name` label is handled
            # per-sample by `CrossplaneScraper` instead, since on the Upjet endpoint `name` is not a
            # duplicate but the only grouping label those metrics have.
            'exclude_labels': ['function_package', 'grpc_target'],
        }

    def create_scraper(self, config: InstanceType) -> CrossplaneScraper:
        return CrossplaneScraper(self, self.get_config_with_defaults(config))

    def get_config_with_defaults(self, config: InstanceType) -> Mapping:
        config = super().get_config_with_defaults(config)

        exclude_metrics = list(config.get('exclude_metrics', []))
        if not is_affirmative(config.get('collect_go_runtime_metrics', False)):
            exclude_metrics.append('^go_')
        if not is_affirmative(config.get('collect_process_metrics', False)):
            exclude_metrics.append('^process_')
        if not is_affirmative(config.get('collect_kubernetes_client_metrics', True)):
            exclude_metrics.extend(['^rest_client_', '^controller_runtime_webhook_', '^certwatcher_'])

        return ChainMap(
            {
                'exclude_metrics': exclude_metrics,
                # The OpenMetrics health service check is deprecated; never let it be emitted.
                'enable_health_service_check': False,
            },
            config,
        )
