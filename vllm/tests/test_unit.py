# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from datadog_checks.base.constants import ServiceCheck
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.vllm import vLLMCheck

from .common import (
    GPU_METRICS_MOCK,
    METRICS_MOCK,
    MOCKED_VERSION_ENDPOINT,
    MOCKED_VERSION_ENDPOINT_RAY,
    get_fixture_path,
)


def register_metrics_response(fake_http_response: Callable[..., Any], instance: dict[str, Any], fixture_file: str):
    fake_http_response(instance['openmetrics_endpoint'], Path(get_fixture_path(fixture_file)).read_bytes())


def register_version_response(fake_http_response: Callable[..., Any], version_endpoint: str):
    fake_http_response(version_endpoint, json_data=json.loads(Path(get_fixture_path('vllm_version.json')).read_text()))


def test_check_vllm(dd_run_check, aggregator, datadog_agent, fake_http_response, instance):
    register_metrics_response(fake_http_response, instance, 'vllm_metrics.txt')
    register_version_response(fake_http_response, MOCKED_VERSION_ENDPOINT)
    check = vLLMCheck("vLLM", {}, [instance])
    check.check_id = "test:123"

    dd_run_check(check)

    for metric in METRICS_MOCK:
        aggregator.assert_metric(metric)
        aggregator.assert_metric_has_tag(metric, "test:test")

    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())
    aggregator.assert_service_check("vllm.openmetrics.health", ServiceCheck.OK)

    version_metadata = _get_version_metadata("0.4.3")
    datadog_agent.assert_metadata("test:123", version_metadata)


@pytest.mark.parametrize(
    'ray_prefix',
    [
        pytest.param('ray_vllm:', id='vllm before 0.11'),
        pytest.param('ray_vllm_', id='vllm 0.11 and later'),
    ],
)
def test_check_vllm_w_ray_prefix(
    dd_run_check, aggregator, datadog_agent, fake_http_response, ray_instance, ray_prefix: str
):
    metrics = Path(get_fixture_path('ray_vllm_metrics.txt')).read_text().replace('ray_vllm:', ray_prefix)
    fake_http_response(ray_instance['openmetrics_endpoint'], metrics.encode())
    register_version_response(fake_http_response, MOCKED_VERSION_ENDPOINT_RAY)
    check = vLLMCheck("vLLM", {}, [ray_instance])
    check.check_id = "test:123"

    dd_run_check(check)

    for metric in METRICS_MOCK:
        aggregator.assert_metric(metric)
        aggregator.assert_metric_has_tag(metric, "test:test")

    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())
    aggregator.assert_service_check("vllm.openmetrics.health", ServiceCheck.OK)

    version_metadata = _get_version_metadata("0.4.3")
    datadog_agent.assert_metadata("test:123", version_metadata)


def test_check_succeeds_when_version_endpoint_is_unavailable(dd_run_check, aggregator, fake_http_response, instance):
    register_metrics_response(fake_http_response, instance, 'vllm_metrics.txt')
    fake_http_response(MOCKED_VERSION_ENDPOINT, status_code=404)
    check = vLLMCheck("vLLM", {}, [instance])

    dd_run_check(check)

    for metric in METRICS_MOCK:
        aggregator.assert_metric(metric)
    aggregator.assert_service_check("vllm.openmetrics.health", ServiceCheck.OK)


@pytest.mark.parametrize(
    ('instance_fixture', 'fixture_file', 'version_endpoint'),
    [
        ('instance', 'vllm_metrics.txt', MOCKED_VERSION_ENDPOINT),
        ('ray_instance', 'ray_vllm_metrics.txt', MOCKED_VERSION_ENDPOINT_RAY),
    ],
)
def test_gpu_metrics_are_not_collected_without_gpu_monitoring(
    dd_run_check,
    aggregator,
    datadog_agent,
    fake_http_response,
    request,
    instance_fixture,
    fixture_file,
    version_endpoint,
):
    instance = request.getfixturevalue(instance_fixture)
    register_metrics_response(fake_http_response, instance, fixture_file)
    register_version_response(fake_http_response, version_endpoint)

    with mock.patch.dict(datadog_agent._config, {'gpu.enabled': False}):
        check = vLLMCheck("vLLM", {}, [instance])
        dd_run_check(check)

    aggregator.assert_metric('vllm.num_requests.running')
    for metric in GPU_METRICS_MOCK:
        aggregator.assert_metric(metric, count=0)


def _get_version_metadata(raw_version):
    major, minor, patch = raw_version.split(".")
    return {
        "version.scheme": "semver",
        "version.major": major,
        "version.minor": minor,
        "version.patch": patch,
        "version.raw": raw_version,
    }


def test_emits_critical_openemtrics_service_check_when_service_is_down(
    dd_run_check, aggregator, instance, fake_http_response
):
    """
    If we fail to reach the openmetrics endpoint the openmetrics service check should report as critical
    """
    fake_http_response(instance['openmetrics_endpoint'], status_code=404)
    check = vLLMCheck("vllm", {}, [instance])
    with pytest.raises(Exception, match='HTTPClientStatusError'):
        dd_run_check(check)

    aggregator.assert_all_metrics_covered()
    aggregator.assert_service_check("vllm.openmetrics.health", ServiceCheck.CRITICAL)
