# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from pathlib import Path
from typing import Callable

import pytest

from datadog_checks.base.constants import ServiceCheck
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.types import InstanceType
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.watermarkpodautoscaler import WatermarkpodautoscalerCheck

# tests/fixtures/metrics.txt is built from the v0.13.0-rc.2 and controller-runtime v0.24.0 metric definitions
# (names, types, labels, buckets), with one WPA default/web and illustrative values.
FIXTURE = Path(__file__).parent / 'fixtures' / 'metrics.txt'

WPA_TAGS = ['wpa_name:web', 'wpa_namespace:default', 'resource_name:web', 'resource_kind:Deployment']


@pytest.mark.unit
def test_check_maps_controller_metrics(
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    instance: InstanceType,
    mock_http_response: Callable[..., None],
):
    mock_http_response(file_path=str(FIXTURE))
    dd_run_check(WatermarkpodautoscalerCheck('watermarkpodautoscaler', {}, [instance]))

    # Every metadata metric the check maps must be emitted. KSM CR metrics (cr.*) come from kubernetes_state_core,
    # not from this check.
    expected = [name for name in get_metadata_metrics() if not name.startswith('watermarkpodautoscaler.cr.')]
    for metric in expected:
        aggregator.assert_metric(metric)
        aggregator.assert_metric_has_tag(metric, 'test:tag')

    for metric in ('watermarkpodautoscaler.value', 'watermarkpodautoscaler.replicas_scaling_effective'):
        for tag in WPA_TAGS:
            aggregator.assert_metric_has_tag(metric, tag)
    aggregator.assert_metric_has_tag('watermarkpodautoscaler.conditions', 'condition:scaling_limited')

    # Typos (high_watermak), labels_info and unselected counters must not leak through.
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics(), check_submission_type=True)
    aggregator.assert_service_check('watermarkpodautoscaler.openmetrics.health', ServiceCheck.OK)
