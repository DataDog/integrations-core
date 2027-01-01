# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import pytest

from datadog_checks.base.types import InstanceType


@pytest.fixture
def instance() -> InstanceType:
    return {'openmetrics_endpoint': 'http://wpa:8383/metrics', 'tags': ['test:tag']}
