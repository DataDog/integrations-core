# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from typing import Any

import pytest

from .common import LIVE_EXCLUDE_METRICS, get_metadata_metrics_excluding


@pytest.mark.e2e
def test_e2e(dd_agent_check: Any) -> None:
    aggregator = dd_agent_check(check_rate=True)

    # The backbone assertion against the real Crossplane core/provider-nop/provider-aws-s3
    # endpoints running in the kind cluster.
    aggregator.assert_metrics_using_metadata(
        get_metadata_metrics_excluding(LIVE_EXCLUDE_METRICS),
        exclude=LIVE_EXCLUDE_METRICS,
        check_symmetric_inclusion=True,
    )

    # Reserved/generic labels are renamed, not collected under their original names.
    aggregator.assert_metric_has_tag_prefix('crossplane.rest_client.requests.count', 'apiserver_host:')
    aggregator.assert_metric_has_tag_prefix('crossplane.engine.watches.started.count', 'watch_type:')
    aggregator.assert_metric_has_tag_prefix('crossplane.upjet_resource.external_api_calls.count', 'cloud_service:')
    aggregator.assert_metric_has_tag_prefix('crossplane.upjet_resource.ttr.count', 'resource_version:')
    for metric_name in (
        'crossplane.rest_client.requests.count',
        'crossplane.engine.watches.started.count',
        'crossplane.upjet_resource.external_api_calls.count',
        'crossplane.upjet_resource.ttr.count',
    ):
        for metric in aggregator.metrics(metric_name):
            tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
            assert not tag_keys & {'host', 'type', 'service', 'version'}

    # `go_info`'s `version` is the Go version, not a managed resource's API version.
    aggregator.assert_metric_has_tag_prefix('crossplane.go.info', 'go_version:go')
    for metric in aggregator.metrics('crossplane.go.info'):
        assert not any(tag.startswith('resource_version:') for tag in metric.tags)

    # `function_package` and `grpc_target` add nothing over the function name and must be dropped.
    for metric in aggregator.metrics('crossplane.function.run_function.request.count'):
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'function_package' not in tag_keys
        assert 'grpc_target' not in tag_keys

    # The workqueue `name` label (always equal to `controller`) must never be collected: dropped on
    # core/provider (where it duplicates `controller`) and promoted to `controller` on the Upjet
    # endpoint (where `name` is the only grouping label those metrics have).
    for metric in aggregator.metrics('crossplane.workqueue.depth'):
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'name' not in tag_keys
        assert 'controller' in tag_keys

    # `gvk` is split into `api_version` and `kind` on the managed resource metrics.
    aggregator.assert_metric_has_tag_prefix('crossplane.managed_resource.exists', 'api_version:')
    aggregator.assert_metric_has_tag_prefix('crossplane.managed_resource.exists', 'kind:')
    for metric in aggregator.metrics('crossplane.managed_resource.exists'):
        assert 'gvk' not in {tag.split(':', 1)[0] for tag in metric.tags}
