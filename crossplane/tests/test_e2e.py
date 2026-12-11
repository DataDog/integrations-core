# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from typing import Any

import pytest

from .common import LIVE_EXCLUDE_METRICS, get_metadata_metrics_excluding


@pytest.mark.e2e
def test_e2e(dd_agent_check: Any):
    aggregator = dd_agent_check(check_rate=True)

    # The backbone assertion against the real Crossplane core and provider-nop
    # endpoints running in the kind cluster.
    aggregator.assert_metrics_using_metadata(
        get_metadata_metrics_excluding(LIVE_EXCLUDE_METRICS),
        exclude=LIVE_EXCLUDE_METRICS,
        check_symmetric_inclusion=True,
    )

    # Reserved/generic labels are renamed, not collected under their original names.
    aggregator.assert_metric_has_tag_prefix('crossplane.rest_client.requests.count', 'apiserver_host:')
    aggregator.assert_metric_has_tag_prefix('crossplane.engine.watches.started.count', 'watch_type:')
    for metric_name in (
        'crossplane.rest_client.requests.count',
        'crossplane.engine.watches.started.count',
    ):
        for metric in aggregator.metrics(metric_name):
            tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
            assert not tag_keys & {'host', 'type', 'service', 'version'}

    # `go_info`'s `version` is the Go version, not a managed resource's API version.
    aggregator.assert_metric_has_tag_prefix('crossplane.go.info', 'go_version:go')

    # `grpc_target` duplicates the function name, so it's dropped; `function_package` keeps versions apart.
    for metric in aggregator.metrics('crossplane.function.run_function.request.count'):
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'grpc_target' not in tag_keys
        assert 'function_package' in tag_keys

    # The workqueue `name` label duplicates `controller` on core and provider-nop, so it's dropped.
    for metric in aggregator.metrics('crossplane.workqueue.depth'):
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'name' not in tag_keys
        assert 'controller' in tag_keys

    # `gvk` is split into `api_version` and `kind` on the managed resource metrics.
    aggregator.assert_metric_has_tag_prefix('crossplane.managed_resource.exists', 'api_version:')
    aggregator.assert_metric_has_tag_prefix('crossplane.managed_resource.exists', 'kind:')
    for metric in aggregator.metrics('crossplane.managed_resource.exists'):
        assert 'gvk' not in {tag.split(':', 1)[0] for tag in metric.tags}
