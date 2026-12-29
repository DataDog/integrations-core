# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
# Generated from integrations-core watermarkpodautoscaler/assets/kubernetes/crds.yaml
# by generate_from_crds_yaml.py. Do not edit.
from datadog_checks.base import OpenMetricsBaseCheckV2

from .metrics import METRIC_MAP


class WatermarkpodautoscalerCheck(OpenMetricsBaseCheckV2):
    __NAMESPACE__ = 'watermarkpodautoscaler'
    DEFAULT_METRIC_LIMIT = 0

    def get_default_config(self):
        return {
            'metrics': [METRIC_MAP],
            'rename_labels': {},
            'exclude_labels': [],
        }
