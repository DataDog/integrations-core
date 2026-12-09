# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from typing import Any, Callable

import pytest

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.crossplane import CrossplaneCheck
from datadog_checks.crossplane.check import split_gvk_label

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

TERRAFORM_PAYLOAD = """# HELP upjet_terraform_running_processes Running Terraform processes.
# TYPE upjet_terraform_running_processes gauge
upjet_terraform_running_processes{type="cli"} 2
upjet_terraform_running_processes{type="provider"} 1
"""


def read_fixture(path: str) -> bytes:
    with open(path, 'rb') as f:
        return f.read()


def _run(
    dd_run_check: Callable[..., None],
    fake_http_response: Callable[..., Any],
    url: str,
    content: bytes | str,
    options: dict[str, Any] | None = None,
) -> CrossplaneCheck:
    fake_http_response(url, content)
    instance = {'openmetrics_endpoint': url, **(options or {})}
    check = CrossplaneCheck('crossplane', {}, [instance])
    dd_run_check(check)
    return check


def tag_keys(tags: list[str]) -> set[str]:
    return {tag.split(':', 1)[0] for tag in tags}


def test_metadata_union(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
):
    # Enable the (off-by-default) Go/process runtime metrics on every endpoint so the metadata
    # cross-check below observes the full documented metric set in a single pass per endpoint.
    _run(dd_run_check, fake_http_response, CORE_URL, read_fixture(CORE_FIXTURE), FULL_METRICS_INSTANCE_OPTIONS)
    _run(dd_run_check, fake_http_response, PROVIDER_URL, read_fixture(PROVIDER_FIXTURE), FULL_METRICS_INSTANCE_OPTIONS)
    _run(dd_run_check, fake_http_response, UPJET_URL, read_fixture(UPJET_FIXTURE), FULL_METRICS_INSTANCE_OPTIONS)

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
    fake_http_response: Callable[..., Any],
):
    # Product requirement: Go and process runtime metrics are off by default.
    _run(dd_run_check, fake_http_response, CORE_URL, read_fixture(CORE_FIXTURE))

    assert aggregator.metrics('crossplane.go.goroutines') == []
    assert aggregator.metrics('crossplane.go.memstats.alloc_bytes') == []
    assert aggregator.metrics('crossplane.process.max_fds') == []
    assert aggregator.metrics('crossplane.process.cpu.seconds.count') == []

    # They can be turned on.
    aggregator.reset()
    _run(
        dd_run_check,
        fake_http_response,
        CORE_URL,
        read_fixture(CORE_FIXTURE),
        {'collect_go_runtime_metrics': True, 'collect_process_metrics': True},
    )
    assert aggregator.metrics('crossplane.go.goroutines') != []
    assert aggregator.metrics('crossplane.process.max_fds') != []


def test_kubernetes_client_metrics_on_by_default_and_can_be_disabled(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
):
    # Product requirement: the Kubernetes API client, webhook, and certwatcher metrics are on by
    # default, and the user can turn them off.
    _run(dd_run_check, fake_http_response, CORE_URL, read_fixture(CORE_FIXTURE))
    assert aggregator.metrics('crossplane.rest_client.requests.count') != []
    assert aggregator.metrics('crossplane.certwatcher.read_certificate.count') != []

    aggregator.reset()
    _run(
        dd_run_check,
        fake_http_response,
        CORE_URL,
        read_fixture(CORE_FIXTURE),
        {'collect_kubernetes_client_metrics': False},
    )
    assert aggregator.metrics('crossplane.rest_client.requests.count') == []
    assert aggregator.metrics('crossplane.certwatcher.read_certificate.count') == []
    assert aggregator.metrics('crossplane.controller_runtime.webhook.panics.count') == []
    assert aggregator.metrics('crossplane.controller_runtime.conversion_webhook_panics.count') == []


def test_workqueue_controller_value_on_upjet(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
):
    _run(dd_run_check, fake_http_response, UPJET_URL, read_fixture(UPJET_FIXTURE))

    aggregator.assert_metric_has_tag(
        'crossplane.workqueue.adds.count', 'controller:managed/s3.aws.upbound.io/v1beta1, kind=bucket'
    )


def test_managed_resource_kind_dimensions(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
):
    # Managed resource metrics get `api_version` and `kind` split out of `gvk`; Upjet metrics carry
    # separate `group`, `version` (renamed `resource_version`) and `kind` labels.
    _run(dd_run_check, fake_http_response, PROVIDER_URL, read_fixture(PROVIDER_FIXTURE))
    aggregator.assert_metric_has_tag('crossplane.managed_resource.exists', 'api_version:nop.crossplane.io/v1alpha1')
    aggregator.assert_metric_has_tag('crossplane.managed_resource.exists', 'kind:NopResource')
    for metric in aggregator.metrics('crossplane.managed_resource.exists'):
        assert 'gvk' not in tag_keys(metric.tags)

    aggregator.reset()
    _run(dd_run_check, fake_http_response, UPJET_URL, read_fixture(UPJET_FIXTURE))
    aggregator.assert_metric_has_tag_prefix('crossplane.upjet_resource.reconcile_delay_seconds.count', 'group:')
    aggregator.assert_metric_has_tag_prefix('crossplane.upjet_resource.reconcile_delay_seconds.count', 'kind:')
    aggregator.assert_metric_has_tag_prefix(
        'crossplane.upjet_resource.reconcile_delay_seconds.count', 'resource_version:'
    )


def test_native_dynamic_go_memstats_alloc_bytes(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
):
    # `go_memstats_alloc_bytes` is exposed as both a gauge and a `_total` counter.
    _run(dd_run_check, fake_http_response, CORE_URL, read_fixture(CORE_FIXTURE), {'collect_go_runtime_metrics': True})

    aggregator.assert_metric('crossplane.go.memstats.alloc_bytes', metric_type=aggregator.GAUGE)
    aggregator.assert_metric('crossplane.go.memstats.alloc_bytes.count', metric_type=aggregator.MONOTONIC_COUNT)


def test_empty_exclude_metrics_option(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
):
    _run(dd_run_check, fake_http_response, CORE_URL, read_fixture(CORE_FIXTURE), {'exclude_metrics': None})

    assert aggregator.metrics('crossplane.workqueue.depth') != []
    assert aggregator.metrics('crossplane.go.goroutines') == []


@pytest.mark.parametrize(
    'url, fixture, options, metric, old_key, new_key',
    [
        pytest.param(
            CORE_URL, CORE_FIXTURE, {}, 'crossplane.rest_client.requests.count', 'host', 'apiserver_host', id='host'
        ),
        pytest.param(
            CORE_URL, CORE_FIXTURE, {}, 'crossplane.engine.watches.started.count', 'type', 'watch_type', id='watch type'
        ),
        pytest.param(
            UPJET_URL,
            UPJET_FIXTURE,
            {},
            'crossplane.upjet_resource.external_api_calls.count',
            'service',
            'cloud_service',
            id='cloud service',
        ),
        pytest.param(
            UPJET_URL,
            UPJET_FIXTURE,
            {},
            'crossplane.upjet_resource.ttr.count',
            'version',
            'resource_version',
            id='resource version',
        ),
        pytest.param(
            UPJET_URL,
            UPJET_FIXTURE,
            {'collect_go_runtime_metrics': True},
            'crossplane.go.info',
            'version',
            'go_version',
            id='go version',
        ),
        pytest.param(
            CORE_URL,
            CORE_FIXTURE,
            {},
            'crossplane.workqueue.adds.count',
            'name',
            'controller',
            id='core workqueue name',
        ),
        pytest.param(
            UPJET_URL,
            UPJET_FIXTURE,
            {},
            'crossplane.workqueue.adds.count',
            'name',
            'controller',
            id='upjet workqueue name',
        ),
    ],
)
def test_label_renamed(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
    url: str,
    fixture: str,
    options: dict[str, Any],
    metric: str,
    old_key: str,
    new_key: str,
):
    _run(dd_run_check, fake_http_response, url, read_fixture(fixture), options)

    metrics = aggregator.metrics(metric)
    assert metrics
    for submitted in metrics:
        keys = tag_keys(submitted.tags)
        assert old_key not in keys
        assert new_key in keys


def test_terraform_process_type_label(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
):
    _run(dd_run_check, fake_http_response, UPJET_URL, TERRAFORM_PAYLOAD)

    aggregator.assert_metric_has_tag('crossplane.upjet_terraform.running_processes', 'process_type:cli')
    aggregator.assert_metric_has_tag('crossplane.upjet_terraform.running_processes', 'process_type:provider')
    for metric in aggregator.metrics('crossplane.upjet_terraform.running_processes'):
        assert not tag_keys(metric.tags) & {'type', 'watch_type'}


@pytest.mark.parametrize(
    'exclude_labels, dropped',
    [
        pytest.param(None, {'function_package', 'grpc_target'}, id='defaults'),
        pytest.param(
            ['function_name'], {'function_package', 'grpc_target', 'function_name'}, id='merged with instance'
        ),
    ],
)
def test_excluded_labels(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    fake_http_response: Callable[..., Any],
    exclude_labels: list[str] | None,
    dropped: set[str],
):
    options = {'exclude_labels': exclude_labels} if exclude_labels else {}
    _run(dd_run_check, fake_http_response, CORE_URL, read_fixture(CORE_FIXTURE), options)

    metrics = aggregator.metrics('crossplane.function.run_function.request.count')
    assert metrics
    for metric in metrics:
        assert not tag_keys(metric.tags) & dropped


@pytest.mark.parametrize(
    'gvk, expected',
    [
        pytest.param(
            's3.aws.upbound.io/v1beta1, Kind=Bucket',
            {'api_version': 's3.aws.upbound.io/v1beta1', 'kind': 'Bucket'},
            id='upjet bucket',
        ),
        pytest.param(
            'nop.crossplane.io/v1alpha1, Kind=NopResource',
            {'api_version': 'nop.crossplane.io/v1alpha1', 'kind': 'NopResource'},
            id='nop resource',
        ),
        pytest.param('unexpected', {'gvk': 'unexpected'}, id='unexpected format kept'),
    ],
)
def test_split_gvk_label(gvk: str, expected: dict[str, str]):
    labels = {'gvk': gvk}
    split_gvk_label(labels)
    assert labels == expected
