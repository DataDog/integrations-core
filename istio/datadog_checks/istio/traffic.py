# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Collection of the `kubernetes.traffic.*` metrics from Istio's standard metrics."""

import re
from collections import defaultdict
from collections.abc import Iterator, Mapping
from math import inf, isfinite
from typing import Any, NamedTuple

from prometheus_client import Metric

from datadog_checks.base import AgentCheck, is_affirmative
from datadog_checks.base.checks.openmetrics.v2.scraper import OpenMetricsCompatibilityScraper
from datadog_checks.base.utils.tagging import tagger

from .traffic_rules import classify_error

DEFAULT_MAX_SERIES = 2000
DETAILS_LABEL = 'response_code_details'


class TrafficMetric(NamedTuple):
    name: str
    # Tags that only some metrics have, to limit the number of series
    extra_tags: frozenset[str] = frozenset()
    is_histogram: bool = False
    is_size: bool = False
    scale: float = 1


CONNECTION_TAGS = frozenset({'error_source', 'error_reason', 'mtls'})
REQUEST_TAGS = CONNECTION_TAGS | {'http_status_code', 'grpc_status_code'}

# Keyed by the name of the metric family, without `_total`
TRAFFIC_METRICS = {
    'istio_requests': TrafficMetric('kubernetes.traffic.request.count', REQUEST_TAGS),
    'istio_request_duration_milliseconds': TrafficMetric(
        'kubernetes.traffic.request.duration', frozenset({'error_source'}), is_histogram=True, scale=0.001
    ),
    'istio_request_bytes': TrafficMetric('kubernetes.traffic.request.size', is_histogram=True, is_size=True),
    'istio_response_bytes': TrafficMetric('kubernetes.traffic.response.size', is_histogram=True, is_size=True),
    'istio_tcp_connections_opened': TrafficMetric('kubernetes.traffic.tcp.connections_opened', CONNECTION_TAGS),
    'istio_tcp_connections_closed': TrafficMetric('kubernetes.traffic.tcp.connections_closed', CONNECTION_TAGS),
    'istio_tcp_sent_bytes': TrafficMetric('kubernetes.traffic.tcp.sent_bytes'),
    'istio_tcp_received_bytes': TrafficMetric('kubernetes.traffic.tcp.received_bytes'),
}

REPORTERS = {'source': 'client', 'destination': 'server', 'waypoint': 'waypoint'}
MTLS = {'mutual_tls': 'true', 'none': 'false'}
EXTERNAL_CLUSTERS = frozenset({'PassthroughCluster', 'BlackHoleCluster'})
SPIFFE_SERVICE_ACCOUNT = re.compile(r'spiffe://[^/]+/ns/[^/]+/sa/([^/]+)')

# Most specific owner first: a pod of an Argo Rollout also has `kube_deployment`, and a pod of a CronJob `kube_job`.
WORKLOAD_KINDS = (
    ('kube_argo_rollout', 'rollout'),
    ('kube_deployment', 'deployment'),
    ('kube_stateful_set', 'statefulset'),
    ('kube_daemon_set', 'daemonset'),
    ('kube_cronjob', 'cronjob'),
    ('kube_job', 'job'),
    ('kube_replica_set', 'replicaset'),
)


class Owner(NamedTuple):
    tag_key: str
    kind: str
    name: str


# The metric and the labels of a raw series, without the bucket bound
SeriesKey = tuple[TrafficMetric, frozenset[tuple[str, str]]]
# The metric and the tags of a submitted series
Context = tuple[TrafficMetric, tuple[str, ...]]


def known(labels: Mapping[str, str], name: str) -> str | None:
    value = labels.get(name)
    return None if value in ('', 'unknown') else value


def endpoint_tags(
    side: str,
    *,
    namespace: str | None,
    workload: str | None,
    principal: str | None,
    owner: Owner | None,
    entity: str = 'unknown',
) -> list[str]:
    """Describe one end of the traffic. An end has either a namespace or an entity."""
    if namespace is None:
        return [f'{side}_entity:{entity}']

    tags = [f'{side}_kube_namespace:{namespace}']
    if owner is not None:
        tags.append(f'{side}_workload_kind:{owner.kind}')
        tags.append(f'{side}_workload_name:{owner.name}')
        tags.append(f'{side}_{owner.tag_key}:{owner.name}')
    elif workload is not None:
        tags.append(f'{side}_workload_name:{workload}')
    if principal and (match := SPIFFE_SERVICE_ACCOUNT.fullmatch(principal)):
        tags.append(f'{side}_kube_service_account:{match.group(1)}')
    return tags


def client_tags(labels: Mapping[str, str], owner: Owner | None) -> list[str]:
    return endpoint_tags(
        'client',
        namespace=known(labels, 'source_workload_namespace'),
        workload=known(labels, 'source_workload'),
        principal=known(labels, 'source_principal'),
        owner=owner,
    )


def server_tags(labels: Mapping[str, str], owner: Owner | None) -> list[str]:
    service = known(labels, 'destination_service_name')
    if service in EXTERNAL_CLUSTERS:
        return ['server_entity:world']

    service_namespace = known(labels, 'destination_service_namespace')
    # Without a matching Service, Istio falls back to the Host header, which callers control
    is_kube_service = labels.get('destination_service', '').startswith(f'{service}.{service_namespace}.svc.')
    workload = known(labels, 'destination_workload')
    if workload is not None:
        namespace = known(labels, 'destination_workload_namespace')
    else:
        # No endpoint was chosen. The workload's namespace can name another one, so only trust the Service's.
        namespace = service_namespace if is_kube_service else None

    tags = endpoint_tags(
        'server',
        namespace=namespace,
        workload=workload,
        principal=known(labels, 'destination_principal'),
        owner=owner,
        # A known service outside of Kubernetes DNS is a ServiceEntry
        entity='world' if service_namespace and not is_kube_service else 'unknown',
    )
    # The server's proxy names any Service that selects the pod, not necessarily the one that was called
    if is_kube_service and labels['reporter'] != 'destination':
        tags.append(f'server_kube_service:{service}')
    return tags


def status_code(value: str | None, valid: range) -> str | None:
    if not value:
        return None
    return value if value.isdecimal() and (value == '0' or int(value) in valid) else 'other'


def extra_tags(labels: Mapping[str, str], names: frozenset[str]) -> Iterator[str]:
    if not names:
        return
    error_source, error_reason = classify_error(labels)
    values = {
        'error_source': error_source,
        'error_reason': error_reason,
        'http_status_code': status_code(labels.get('response_code'), range(100, 600)),
        'grpc_status_code': status_code(labels.get('grpc_response_status'), range(17)),
        'mtls': MTLS.get(labels.get('connection_security_policy', '')),
    }
    for name, value in values.items():
        if name in names and value is not None:
            yield f'{name}:{value}'


def split_buckets(cumulative: Mapping[float, float]) -> Iterator[tuple[tuple[float, float], float]]:
    lower_bound = previous = 0.0
    for upper_bound in sorted(cumulative):
        yield (lower_bound, upper_bound), cumulative[upper_bound] - previous
        lower_bound, previous = upper_bound, cumulative[upper_bound]


class TrafficCollector:
    """Turns the raw Istio series of one proxy into `kubernetes.traffic.*` metrics.

    Several raw series become one of ours, because most labels are dropped. Sending each total as a monotonic count
    would make the Agent subtract unrelated totals, so the increase of every raw series is computed here.
    """

    def __init__(self, check: AgentCheck, tags: list[str], *, scrapes_endpoint_pod: bool):
        instance = check.instance
        self.check = check
        self.pod_uid = instance.get('kubernetes_traffic_pod_uid')
        self.collect_sizes = is_affirmative(instance.get('kubernetes_traffic_collect_sizes', False))
        self.collapse_client = is_affirmative(instance.get('kubernetes_traffic_collapse_client', False))
        self.max_series = int(instance.get('kubernetes_traffic_max_series', DEFAULT_MAX_SERIES))
        self.health_tags = [*tags, 'proxy:istio', f'pod_name:{instance["kubernetes_traffic_pod_name"]}']
        # False for ztunnel, which reports the traffic of other pods
        self.scrapes_endpoint_pod = scrapes_endpoint_pod
        self.owner: Owner | None = None

        # Values of the current and of the last complete scrape, by bucket bound. Counters use the bound `inf`.
        self.current: dict[SeriesKey, dict[float, float]] = {}
        self.last: dict[SeriesKey, dict[float, float]] = {}
        self.contexts: dict[SeriesKey, Context] = {}
        self.admitted: set[Context] = set()
        self.received_metrics = False
        self.missed_scrape = False

    def start_scrape(self) -> None:
        self.current = {}
        self.received_metrics = False

    def observe(self, metric: Metric) -> None:
        self.received_metrics = True
        traffic_metric = TRAFFIC_METRICS.get(metric.name.removesuffix('_total'))
        if traffic_metric is None or (traffic_metric.is_size and not self.collect_sizes):
            return

        suffix = '_bucket' if traffic_metric.is_histogram else '_total'
        for sample in metric.samples:
            if (
                not sample.name.endswith(suffix)
                or not isfinite(sample.value)
                or sample.labels.get('reporter') not in REPORTERS
            ):
                continue
            labels = dict(sample.labels)
            bound = float(labels.pop('le')) if traffic_metric.is_histogram else inf
            self.current.setdefault((traffic_metric, frozenset(labels.items())), {})[bound] = sample.value

    def finish_scrape(self, flush_first_value: bool) -> None:
        """Submit what changed since the last scrape. New series only count when `flush_first_value` is set."""
        if not self.received_metrics:
            # The endpoint was down and connection errors are ignored
            self.missed_scrape = True
            return
        flush_first_value = flush_first_value and not self.missed_scrape
        self.missed_scrape = False
        self._resolve_owner()

        totals: dict[Context, dict[tuple[float, float], float]] = {}
        overflow = 0
        for key, values in self.current.items():
            last = self.last.get(key)
            if last is None:
                if not flush_first_value:
                    continue
                last = {}
            if any(value < last.get(bound, 0) for bound, value in values.items()):
                # The proxy restarted
                last = {}
            increases = {bound: value - last.get(bound, 0) for bound, value in values.items()}
            if not any(increases.values()):
                continue

            context = self._get_context(key)
            if context not in self.admitted:
                if len(self.admitted) >= self.max_series:
                    overflow += 1
                    continue
                self.admitted.add(context)
            buckets = totals.setdefault(context, defaultdict(float))
            for bounds, increase in split_buckets(increases):
                buckets[bounds] += increase

        for context, buckets in totals.items():
            self._submit(context, buckets)
        if overflow:
            self.check.count('kubernetes.traffic.series_overflow', overflow, tags=self.health_tags, raw=True)

        # Forget the series that the proxy no longer exposes
        self.last = self.current
        self.contexts = {key: context for key, context in self.contexts.items() if key in self.current}
        self.admitted.intersection_update(self.contexts.values())

    def submit_health(self) -> None:
        status = AgentCheck.OK if self.received_metrics else AgentCheck.CRITICAL
        self.check.service_check('kubernetes.traffic.up', status, tags=self.health_tags, raw=True)

    def _submit(self, context: Context, buckets: Mapping[tuple[float, float], float]) -> None:
        metric, tags = context
        for (lower_bound, upper_bound), value in buckets.items():
            if value <= 0:
                continue
            if metric.is_histogram:
                self.check.submit_histogram_bucket(
                    metric.name,
                    value,
                    lower_bound * metric.scale,
                    upper_bound * metric.scale,
                    False,
                    None,
                    list(tags),
                    raw=True,
                )
            else:
                self.check.count(metric.name, value, tags=list(tags), raw=True)

    def _resolve_owner(self) -> None:
        """Get the kind of the scraped pod's workload, which Istio does not report."""
        if self.owner is not None or not self.pod_uid or not self.scrapes_endpoint_pod:
            return
        tags = tagger.tag(f'kubernetes_pod_uid://{self.pod_uid}', tagger.ORCHESTRATOR) or []
        values = dict(tag.split(':', 1) for tag in tags if ':' in tag)
        for tag_key, kind in WORKLOAD_KINDS:
            if name := values.get(tag_key):
                self.owner = Owner(tag_key, kind, name)
                # The tagger can learn about a pod after the first scrape
                self.contexts.clear()
                self.admitted.clear()
                return

    def _get_context(self, key: SeriesKey) -> Context:
        if key not in self.contexts:
            metric, label_items = key
            labels = dict(label_items)
            reporter = REPORTERS[labels['reporter']]

            tags = [*self.health_tags, f'reporter:{reporter}']
            tags.append(f'protocol:{labels.get("request_protocol") or "unknown"}')
            if not (self.collapse_client and reporter == 'server'):
                tags.extend(client_tags(labels, self.owner if reporter == 'client' else None))
            tags.extend(server_tags(labels, self.owner if reporter == 'server' else None))
            tags.extend(extra_tags(labels, metric.extra_tags))
            self.contexts[key] = (metric, tuple(sorted(set(tags))))
        return self.contexts[key]


class TrafficScraper(OpenMetricsCompatibilityScraper):
    """Collects the traffic metrics during the regular scrape, without changing what that scrape submits."""

    def __init__(self, check: AgentCheck, config: Mapping[str, Any], *, scrapes_endpoint_pod: bool):
        super().__init__(check, config)
        endpoint_tag = f'endpoint:{self.endpoint}'
        self.traffic = TrafficCollector(
            check,
            [tag for tag in self.static_tags if tag != endpoint_tag],
            scrapes_endpoint_pod=scrapes_endpoint_pod,
        )

    def scrape(self) -> None:
        self.traffic.start_scrape()
        try:
            super().scrape()
        except Exception:
            self.traffic.received_metrics = False
            raise
        finally:
            self.traffic.submit_health()

    def yield_metrics(self, runtime_data: dict[str, Any]) -> Iterator[Metric]:
        yield from super().yield_metrics(runtime_data)
        self.traffic.finish_scrape(runtime_data['flush_first_value'])

    def parse_metrics(self) -> Iterator[Metric]:
        # Hooked here so that `exclude_metrics` can drop the `istio.*` metrics and keep these
        for metric in super().parse_metrics():
            self.traffic.observe(metric)
            merge_details(metric)
            yield metric


def merge_details(metric: Metric) -> None:
    """Remove `response_code_details`, which only exists for the error rules, from the series of the regular scrape.

    The values are added up, because series that differ only by an ignored label corrupt each other in the Agent.
    """
    if not any(DETAILS_LABEL in sample.labels for sample in metric.samples):
        return
    merged = {}
    for sample in metric.samples:
        labels = {name: value for name, value in sample.labels.items() if name != DETAILS_LABEL}
        key = (sample.name, frozenset(labels.items()))
        value = sample.value + (merged[key].value if key in merged else 0)
        merged[key] = sample._replace(labels=labels, value=value)
    metric.samples = list(merged.values())
