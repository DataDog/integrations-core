# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from pathlib import Path
from unittest import mock

import pytest

from datadog_checks.base.constants import ServiceCheck
from datadog_checks.base.errors import SkipInstanceError
from datadog_checks.base.stubs import datadog_agent
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.llm_d import LlmDCheck

from .common import (
    COORDINATOR_HISTOGRAMS,
    COORDINATOR_METRICS,
    ROUTER_HISTOGRAMS,
    ROUTER_METRICS,
    SIDECAR_HISTOGRAMS,
    SIDECAR_METRICS,
    get_fixture_path,
)


def run_check(dd_run_check, fake_http_response, instance, fixture_file):
    fake_http_response(instance['openmetrics_endpoint'], Path(get_fixture_path(fixture_file)).read_bytes())
    check = LlmDCheck('llm_d', {}, [instance])
    dd_run_check(check)


@pytest.mark.parametrize(
    ('fixture_file', 'metrics', 'histograms'),
    [
        pytest.param('llm_d_router_metrics.txt', ROUTER_METRICS, ROUTER_HISTOGRAMS, id='router'),
        pytest.param('llm_d_sidecar_metrics.txt', SIDECAR_METRICS, SIDECAR_HISTOGRAMS, id='sidecar'),
        pytest.param('llm_d_coordinator_metrics.txt', COORDINATOR_METRICS, COORDINATOR_HISTOGRAMS, id='coordinator'),
    ],
)
def test_check_collects_mapped_metrics(
    dd_run_check, aggregator, fake_http_response, router_instance, fixture_file, metrics, histograms
):
    run_check(dd_run_check, fake_http_response, router_instance, fixture_file)

    for metric in metrics:
        aggregator.assert_metric(metric)
        aggregator.assert_metric_has_tag(metric, 'test:test')

    for metric in histograms:
        aggregator.assert_histogram_bucket(
            metric, None, None, None, monotonic=True, hostname=None, tags=None, at_least=1
        )

    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())
    aggregator.assert_service_check('llm_d_inference.openmetrics.health', ServiceCheck.OK)


@pytest.mark.parametrize(
    ('fixture_file', 'metric', 'tag'),
    [
        ('llm_d_router_metrics.txt', 'llm_d_inference.epp.pool.ready_endpoints', 'llm_d_pool:llm-d-epp'),
        ('llm_d_router_metrics.txt', 'llm_d_inference.epp.endpoint.queue_size', 'llm_d_pool:llm-d-epp'),
        ('llm_d_router_metrics.txt', 'llm_d_inference.epp.flow_control.pool_saturation', 'llm_d_pool:llm-d-epp'),
        ('llm_d_router_metrics.txt', 'llm_d_inference.epp.scheduler.attempts.count', 'endpoint_namespace:llm-d'),
        ('llm_d_router_metrics.txt', 'llm_d_inference.epp.scheduler.attempts.count', 'endpoint_port:8000'),
        ('llm_d_router_metrics.txt', 'llm_d_inference.epp.inflight.requests', 'endpoint_namespace:llm-d'),
    ],
)
def test_labels_are_renamed_to_avoid_collisions(
    dd_run_check, aggregator, fake_http_response, router_instance, fixture_file, metric, tag
):
    run_check(dd_run_check, fake_http_response, router_instance, fixture_file)

    aggregator.assert_metric_has_tag(metric, tag)


def test_inference_pool_tag_is_not_derived_from_epp_labels(
    dd_run_check, aggregator, fake_http_response, router_instance
):
    # The pod annotation is the only source of `inference_pool`; a second value from the EPP splits deployments.
    run_check(dd_run_check, fake_http_response, router_instance, 'llm_d_router_metrics.txt')

    for metric in aggregator.metric_names:
        for sample in aggregator.metrics(metric):
            assert not any(tag.startswith('inference_pool:') for tag in sample.tags), (metric, sample.tags)


def test_emits_critical_openmetrics_service_check_when_service_is_down(
    dd_run_check, aggregator, router_instance, fake_http_response
):
    fake_http_response(router_instance['openmetrics_endpoint'], status_code=404)
    check = LlmDCheck('llm_d', {}, [router_instance])

    with pytest.raises(Exception, match='HTTPClientStatusError'):
        dd_run_check(check)

    aggregator.assert_all_metrics_covered()
    aggregator.assert_service_check('llm_d_inference.openmetrics.health', ServiceCheck.CRITICAL)


def test_check_skipped_when_gpu_monitoring_disabled(router_instance):
    with mock.patch.dict(datadog_agent._config, {'gpu.enabled': False}):
        with pytest.raises(SkipInstanceError):
            LlmDCheck('llm_d', {}, [router_instance])
