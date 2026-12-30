# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections import ChainMap

from datadog_checks.base import ConfigurationError, OpenMetricsBaseCheckV2, is_affirmative
from datadog_checks.base.checks.openmetrics.v2.scraper import OpenMetricsCompatibilityScraper

from .constants import ISTIOD_NAMESPACE
from .metrics import (
    ISTIOD_METRICS,
    ISTIOD_VERSION,
    MESH_METRICS,
    WAYPOINT_METRICS,
    ZTUNNEL_METRICS,
    construct_metrics_config,
)
from .traffic import TrafficScraper


class IstioCheckV2(OpenMetricsBaseCheckV2):
    AGNOSTIC_HTTP_CLIENT = True
    DEFAULT_METRIC_LIMIT = 0

    def __init__(self, name, init_config, instances):
        super(IstioCheckV2, self).__init__(name, init_config, instances)
        self.check_initializations.appendleft(self._parse_config)

    def _parse_config(self):
        self.scraper_configs = []
        istiod_endpoint = self.instance.get("istiod_endpoint")
        istiod_namespace = self.instance.get("namespace", ISTIOD_NAMESPACE)

        # Auto-detect istio_mode based on configured endpoints
        ztunnel_endpoint = self.instance.get("ztunnel_endpoint")
        waypoint_endpoint = self.instance.get("waypoint_endpoint")

        # If istio_mode is not explicitly set and ambient endpoints are configured, auto-enable ambient mode
        if "istio_mode" not in self.instance and (ztunnel_endpoint or waypoint_endpoint):
            istio_mode = "ambient"
        else:
            istio_mode = self.instance.get("istio_mode", "sidecar")

        if istio_mode == "ambient":
            self._parse_ambient_config(istiod_endpoint, istiod_namespace)
        elif istio_mode == "sidecar":
            self._parse_sidecar_config(istiod_endpoint, istiod_namespace)
        else:
            raise ConfigurationError(f"Invalid istio_mode '{istio_mode}'. Must be either 'sidecar' or 'ambient'.")

        if self._collects_traffic():
            if not self.instance.get('kubernetes_traffic_pod_name'):
                raise ConfigurationError(
                    '`kubernetes_traffic_pod_name` is required when `collect_kubernetes_traffic` is enabled.'
                )
            if istio_mode == 'ambient' and ztunnel_endpoint and waypoint_endpoint:
                raise ConfigurationError(
                    '`collect_kubernetes_traffic` describes a single proxy pod. '
                    'Configure `ztunnel_endpoint` and `waypoint_endpoint` in separate instances.'
                )

    def _collects_traffic(self) -> bool:
        return is_affirmative(self.instance.get('collect_kubernetes_traffic', False))

    def _parse_sidecar_config(self, istiod_endpoint, istiod_namespace):
        """Parse configuration for sidecar mode (traditional Istio deployment)."""
        mesh_endpoint = self.instance.get("istio_mesh_endpoint")
        mesh_namespace = istiod_namespace + ".mesh"

        if not mesh_endpoint and not istiod_endpoint:
            raise ConfigurationError(
                "Must specify at least one of the following endpoints: `istio_mesh_endpoint` or `istiod_endpoint`."
            )

        if mesh_endpoint:
            self.scraper_configs.append(self._generate_config(mesh_endpoint, MESH_METRICS, mesh_namespace))
        if istiod_endpoint:
            self.scraper_configs.append(self._generate_config(istiod_endpoint, ISTIOD_METRICS, istiod_namespace))

    def _parse_ambient_config(self, istiod_endpoint, istiod_namespace):
        """Parse configuration for ambient mode (sidecar-less Istio deployment)."""
        ztunnel_endpoint = self.instance.get("ztunnel_endpoint")
        waypoint_endpoint = self.instance.get("waypoint_endpoint")

        if not ztunnel_endpoint and not waypoint_endpoint and not istiod_endpoint:
            raise ConfigurationError(
                "In ambient mode, must specify at least one of: "
                "`ztunnel_endpoint`, `waypoint_endpoint`, or `istiod_endpoint`."
            )

        # Ztunnel uses the modern OpenMetrics counter convention; force the v2 parser so counters are not dropped.
        ztunnel_namespace = istiod_namespace + ".ztunnel"
        if ztunnel_endpoint:
            if not is_affirmative(self.instance.get("use_latest_spec", True)):
                self.log.warning(
                    "`use_latest_spec: false` is set with `ztunnel_endpoint` configured. "
                    "ztunnel emits the modern OpenMetrics counter convention which the "
                    "legacy parser silently drops, so every ztunnel counter metric will be "
                    "missed. Remove `use_latest_spec: false` to restore ztunnel metrics."
                )
            self.scraper_configs.append(
                self._generate_config(
                    ztunnel_endpoint,
                    ZTUNNEL_METRICS,
                    ztunnel_namespace,
                    scraper_defaults={'use_latest_spec': True},
                )
            )

        # Waypoint provides L7 HTTP/gRPC metrics (optional in ambient mode)
        waypoint_namespace = istiod_namespace + ".waypoint"
        if waypoint_endpoint:
            self.scraper_configs.append(self._generate_config(waypoint_endpoint, WAYPOINT_METRICS, waypoint_namespace))

        # Control plane metrics are the same for both modes
        if istiod_endpoint:
            self.scraper_configs.append(self._generate_config(istiod_endpoint, ISTIOD_METRICS, istiod_namespace))

    def _generate_config(self, endpoint, metrics, namespace, *, scraper_defaults=None):
        metrics = construct_metrics_config(metrics)
        metrics.append(ISTIOD_VERSION)
        config = {**(scraper_defaults or {}), 'openmetrics_endpoint': endpoint, 'metrics': metrics}
        # Instance keys override scraper_defaults; per-scraper namespace is restored on the next line.
        config.update(self.instance)
        config['namespace'] = namespace
        return config

    def create_scraper(self, config):
        endpoint = config['openmetrics_endpoint']
        config = self.get_config_with_defaults(config)
        if self._collects_traffic() and endpoint != self.instance.get('istiod_endpoint'):
            return TrafficScraper(
                self, config, scrapes_endpoint_pod=endpoint == self.instance.get('istio_mesh_endpoint')
            )
        return OpenMetricsCompatibilityScraper(self, config)

    def get_config_with_defaults(self, config):
        return ChainMap(config, {'metrics': config.pop('metrics'), 'namespace': config.pop('namespace')})
