# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from typing import Callable

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.crossplane import CrossplaneCheck

from .common import (
    CORE_FIXTURE,
    CORE_URL,
    DOC_ONLY_EXCLUDE_METRICS,
    FULL_METRICS_INSTANCE_OPTIONS,
    PROVIDER_FIXTURE,
    PROVIDER_URL,
    UPJET_FIXTURE,
    UPJET_URL,
    get_metadata_metrics_excluding,
)


def _run(dd_run_check, mock_http_response, url, fixture_path, options=None):
    mock_http_response(file_path=fixture_path)
    instance = {'openmetrics_endpoint': url, **(options or {})}
    check = CrossplaneCheck('crossplane', {}, [instance])
    dd_run_check(check)
    return check


def test_metadata_union(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # Enable the (off-by-default) Go/process runtime metrics on every endpoint so the metadata
    # cross-check below observes the full documented metric set in a single pass per endpoint.
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE, FULL_METRICS_INSTANCE_OPTIONS)
    _run(dd_run_check, mock_http_response, PROVIDER_URL, PROVIDER_FIXTURE, FULL_METRICS_INSTANCE_OPTIONS)
    _run(dd_run_check, mock_http_response, UPJET_URL, UPJET_FIXTURE, FULL_METRICS_INSTANCE_OPTIONS)

    # The backbone assertion: every metric emitted is declared in metadata.csv with the right
    # submission type, and every metric in metadata.csv (other than the doc-only families absent
    # from every captured endpoint) is actually emitted by the union of the three endpoints.
    aggregator.assert_metrics_using_metadata(
        get_metadata_metrics_excluding(DOC_ONLY_EXCLUDE_METRICS),
        check_submission_type=True,
        check_symmetric_inclusion=True,
    )


def test_go_and_process_runtime_metrics_off_by_default(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # Product requirement: Go and process runtime metrics are off by default.
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE)

    assert aggregator.metrics('crossplane.go.goroutines') == []
    assert aggregator.metrics('crossplane.go.memstats.alloc_bytes') == []
    assert aggregator.metrics('crossplane.process.max_fds') == []
    assert aggregator.metrics('crossplane.process.cpu_seconds.count') == []

    # They can be turned on.
    aggregator.reset()
    _run(
        dd_run_check,
        mock_http_response,
        CORE_URL,
        CORE_FIXTURE,
        {'collect_go_runtime_metrics': True, 'collect_process_metrics': True},
    )
    assert aggregator.metrics('crossplane.go.goroutines') != []
    assert aggregator.metrics('crossplane.process.max_fds') != []


def test_kubernetes_client_metrics_on_by_default_and_can_be_disabled(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # Product requirement: the Kubernetes API client, webhook, and certwatcher metrics are on by
    # default, and the user can turn them off.
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE)
    assert aggregator.metrics('crossplane.rest_client.requests.count') != []
    assert aggregator.metrics('crossplane.certwatcher.read_certificate.count') != []

    aggregator.reset()
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE, {'collect_kubernetes_client_metrics': False})
    assert aggregator.metrics('crossplane.rest_client.requests.count') == []
    assert aggregator.metrics('crossplane.certwatcher.read_certificate.count') == []
    assert aggregator.metrics('crossplane.controller_runtime.webhook.panics.count') == []


def test_workqueue_name_label_dropped_when_redundant_with_controller(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # Product requirement: the workqueue `name` label always carries the same value as
    # `controller` on core/provider, and must not be collected as a separate dimension.
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE)

    metrics = aggregator.metrics('crossplane.workqueue.adds.count')
    assert metrics
    for metric in metrics:
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'name' not in tag_keys
        assert 'controller' in tag_keys


def test_workqueue_name_promoted_to_controller_on_upjet(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # On the Upjet endpoint, workqueue metrics only carry `name`, which is the controller's
    # identity and the only grouping dimension those metrics have, so it must be promoted to
    # `controller` instead of being dropped.
    _run(dd_run_check, mock_http_response, UPJET_URL, UPJET_FIXTURE)

    metrics = aggregator.metrics('crossplane.workqueue.adds.count')
    assert metrics
    for metric in metrics:
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'name' not in tag_keys
        assert 'controller' in tag_keys
    aggregator.assert_metric_has_tag(
        'crossplane.workqueue.adds.count', 'controller:managed/s3.aws.upbound.io/v1beta1, kind=bucket'
    )


def test_reserved_and_generic_labels_are_renamed(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # Reserved Datadog tag keys and overly generic label names are renamed so they keep their
    # meaning and do not collide with the Agent's own tags: `host` is the Kubernetes API server
    # host the client calls (not the Agent host), and `type` is the kind of object a controller
    # watch was started for.
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE)

    aggregator.assert_metric_has_tag_prefix('crossplane.rest_client.requests.count', 'apiserver_host:')
    for metric in aggregator.metrics('crossplane.rest_client.requests.count'):
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'host' not in tag_keys

    aggregator.assert_metric_has_tag_prefix('crossplane.engine.watches.started.count', 'watch_type:')
    for metric in aggregator.metrics('crossplane.engine.watches.started.count'):
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'type' not in tag_keys


def test_cloud_service_and_resource_version_labels_are_renamed(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # `service` means the cloud service an Upjet provider calls, and `version` means the managed
    # resource's API version, neither of which is a Datadog `service`/`version`, so both are
    # renamed instead of being collected under their generic names.
    _run(dd_run_check, mock_http_response, UPJET_URL, UPJET_FIXTURE)

    aggregator.assert_metric_has_tag_prefix('crossplane.upjet_resource.external_api_calls.count', 'cloud_service:')
    for metric in aggregator.metrics('crossplane.upjet_resource.external_api_calls.count'):
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'service' not in tag_keys

    aggregator.assert_metric_has_tag_prefix('crossplane.upjet_resource.ttr.count', 'resource_version:')
    for metric in aggregator.metrics('crossplane.upjet_resource.ttr.count'):
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'version' not in tag_keys


def test_function_package_and_grpc_target_dropped(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # `function_package` includes the image tag (splits series on every function upgrade) and
    # `grpc_target` duplicates the function name: neither adds anything over the function name and
    # both must be dropped.
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE)

    metrics = aggregator.metrics('crossplane.function.run_function.request.count')
    assert metrics
    for metric in metrics:
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert 'function_package' not in tag_keys
        assert 'grpc_target' not in tag_keys
        assert 'function_name' in tag_keys


def test_managed_resource_kind_dimensions(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # The managed resource metrics carry the resource's API group and kind combined in one `gvk`
    # value, while the Upjet metrics carry separate `group`, `version` (renamed `resource_version`)
    # and `kind` labels: both shapes must flow through untouched/renamed, not be collapsed further.
    _run(dd_run_check, mock_http_response, PROVIDER_URL, PROVIDER_FIXTURE)
    aggregator.assert_metric_has_tag_prefix('crossplane.managed_resource.exists', 'gvk:')

    aggregator.reset()
    _run(dd_run_check, mock_http_response, UPJET_URL, UPJET_FIXTURE)
    aggregator.assert_metric_has_tag_prefix('crossplane.upjet_resource.reconcile_delay_seconds.count', 'group:')
    aggregator.assert_metric_has_tag_prefix('crossplane.upjet_resource.reconcile_delay_seconds.count', 'kind:')
    aggregator.assert_metric_has_tag_prefix(
        'crossplane.upjet_resource.reconcile_delay_seconds.count', 'resource_version:'
    )


def test_native_dynamic_go_memstats_alloc_bytes(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    # `go_memstats_alloc_bytes` is exposed as both a gauge and a `_total` counter; each sample must
    # be submitted under its own type.
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE, {'collect_go_runtime_metrics': True})

    # Both the gauge and the counter samples must be present; the metadata cross-check in
    # test_metadata_union verifies their submission types match metadata.csv.
    assert aggregator.metrics('crossplane.go.memstats.alloc_bytes') != []
    assert aggregator.metrics('crossplane.go.memstats.alloc_bytes.count') != []


def test_go_info_version_label_renamed_to_go_version(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    _run(dd_run_check, mock_http_response, UPJET_URL, UPJET_FIXTURE, {'collect_go_runtime_metrics': True})

    aggregator.assert_metric_has_tag_prefix('crossplane.go.info', 'go_version:go')
    for metric in aggregator.metrics('crossplane.go.info'):
        assert not any(tag.startswith('resource_version:') for tag in metric.tags)


def test_instance_exclude_labels_keep_check_defaults(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE, {'exclude_labels': ['function_name']})

    metrics = aggregator.metrics('crossplane.function.run_function.request.count')
    assert metrics
    for metric in metrics:
        tag_keys = {tag.split(':', 1)[0] for tag in metric.tags}
        assert not tag_keys & {'function_package', 'grpc_target', 'function_name'}


def test_empty_exclude_metrics_option(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    mock_http_response: Callable[..., None],
) -> None:
    _run(dd_run_check, mock_http_response, CORE_URL, CORE_FIXTURE, {'exclude_metrics': None})

    assert aggregator.metrics('crossplane.workqueue.depth') != []
    assert aggregator.metrics('crossplane.go.goroutines') == []
