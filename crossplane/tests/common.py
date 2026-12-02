# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os

from datadog_checks.dev.utils import get_metadata_metrics

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES_DIR = os.path.join(HERE, 'fixtures')

CORE_FIXTURE = os.path.join(FIXTURES_DIR, 'core_metrics.txt')
PROVIDER_FIXTURE = os.path.join(FIXTURES_DIR, 'provider_metrics.txt')
UPJET_FIXTURE = os.path.join(FIXTURES_DIR, 'upjet_metrics.txt')

CORE_URL = 'http://core.example.com:8080/metrics'
PROVIDER_URL = 'http://provider.example.com:8080/metrics'
UPJET_URL = 'http://upjet.example.com:8080/metrics'

# The Crossplane kind lab's in-cluster Services (see tests/kind/README.md and
# tests/kind/metrics-services.yaml/provider-aws.yaml).
NAMESPACE = 'crossplane-system'
METRICS_PORT = 8080
CORE_SERVICE = 'crossplane-metrics'
PROVIDER_SERVICE = 'provider-nop-metrics'
UPJET_SERVICE = 'provider-aws-s3-metrics'

CORE_ENDPOINT = f'http://{CORE_SERVICE}.{NAMESPACE}.svc.cluster.local:{METRICS_PORT}/metrics'
PROVIDER_ENDPOINT = f'http://{PROVIDER_SERVICE}.{NAMESPACE}.svc.cluster.local:{METRICS_PORT}/metrics'
UPJET_ENDPOINT = f'http://{UPJET_SERVICE}.{NAMESPACE}.svc.cluster.local:{METRICS_PORT}/metrics'

CORE_SERVICE_PROXY = f'/api/v1/namespaces/{NAMESPACE}/services/{CORE_SERVICE}:{METRICS_PORT}/proxy/metrics'
PROVIDER_SERVICE_PROXY = f'/api/v1/namespaces/{NAMESPACE}/services/{PROVIDER_SERVICE}:{METRICS_PORT}/proxy/metrics'
UPJET_SERVICE_PROXY = f'/api/v1/namespaces/{NAMESPACE}/services/{UPJET_SERVICE}:{METRICS_PORT}/proxy/metrics'

# `go_*`/`process_*` runtime metrics and the Kubernetes API client/webhook/certwatcher metrics are
# opt-in/opt-out respectively (see check.py's `get_default_config`). Enabling the runtime metrics
# here lets the metadata cross-check observe the full documented metric set; the Kubernetes client
# metrics are already on by default.
FULL_METRICS_INSTANCE_OPTIONS = {
    'collect_go_runtime_metrics': True,
    'collect_process_metrics': True,
}

# Officially documented metric families (per the build handoff, sourced from
# https://docs.crossplane.io/latest/guides/metrics/ and the Upjet `pkg/metrics` package) that are
# declared in metadata.csv but are absent from every captured endpoint fixture: the circuit
# breaker, controller/watch stop counters, the function response cache, managed resource
# deletion/drift histograms, and the Upjet resource-deletion and Terraform CLI families. None of
# these ever appear in the captured exposition snapshots, so they must be excluded from the unit
# metadata cross-check. They are also excluded live: the kind lab's short-lived run does not
# trigger a circuit breaker transition, a controller/watch stop, deletions/drift, or enable the
# function response cache or expose Terraform CLI internals, so they remain genuinely unobserved
# there too.
DOC_ONLY_EXCLUDE_METRICS = [
    'crossplane.circuit_breaker.opens.count',
    'crossplane.circuit_breaker.closes.count',
    'crossplane.engine.controllers.stopped.count',
    'crossplane.engine.watches.stopped.count',
    'crossplane.function.response_cache.hits.count',
    'crossplane.function.response_cache.misses.count',
    'crossplane.function.response_cache.errors.count',
    'crossplane.function.response_cache.writes.count',
    'crossplane.function.response_cache.deletes.count',
    'crossplane.function.response_cache.bytes_written.count',
    'crossplane.function.response_cache.bytes_deleted.count',
    'crossplane.function.response_cache.read_seconds.bucket',
    'crossplane.function.response_cache.read_seconds.count',
    'crossplane.function.response_cache.read_seconds.sum',
    'crossplane.function.response_cache.write_seconds.bucket',
    'crossplane.function.response_cache.write_seconds.count',
    'crossplane.function.response_cache.write_seconds.sum',
    'crossplane.managed_resource.deletion_seconds.bucket',
    'crossplane.managed_resource.deletion_seconds.count',
    'crossplane.managed_resource.deletion_seconds.sum',
    'crossplane.managed_resource.drift_seconds.bucket',
    'crossplane.managed_resource.drift_seconds.count',
    'crossplane.managed_resource.drift_seconds.sum',
    'crossplane.upjet_resource.deletion_seconds.bucket',
    'crossplane.upjet_resource.deletion_seconds.count',
    'crossplane.upjet_resource.deletion_seconds.sum',
    'crossplane.upjet_terraform.cli_duration.bucket',
    'crossplane.upjet_terraform.cli_duration.count',
    'crossplane.upjet_terraform.cli_duration.sum',
    'crossplane.upjet_terraform.active_cli_invocations',
    'crossplane.upjet_terraform.running_processes',
]

# No additional metrics are excluded live: the kind lab creates composite resources reconciled
# through a pipeline function (so function run metrics appear), managed resources on both the
# `provider-nop` and Upjet `provider-aws-s3` providers (so managed-resource state/readiness and
# Upjet external-API-call/TTR/reconcile-delay metrics appear), and every other declared family is
# either unconditionally registered by controller-runtime/the Go Prometheus client at startup
# (webhook, workqueue, rest_client, certwatcher, leader_election, go_*, process_*) or is one of the
# doc-only families above.
LIVE_EXCLUDE_METRICS = list(DOC_ONLY_EXCLUDE_METRICS)


def get_metadata_metrics_excluding(excluded_names):
    """`get_metadata_metrics()`, minus the given metric names.

    `AggregatorStub.assert_metrics_using_metadata`'s `exclude` argument only skips metrics that
    were *submitted* but are not in `metadata.csv`; with `check_symmetric_inclusion=True` it does
    not exempt a metadata.csv entry from the "was it submitted" check. Removing the doc-only
    entries from the metadata dict itself is what actually excludes them from that check.
    """
    excluded = set(excluded_names)
    return {name: info for name, info in get_metadata_metrics().items() if name not in excluded}
