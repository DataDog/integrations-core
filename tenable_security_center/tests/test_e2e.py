# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from typing import Any

import pytest


@pytest.mark.e2e
def test_e2e(dd_agent_check: Any, e2e_instance: dict[str, Any]) -> None:
    instance = e2e_instance
    aggregator = dd_agent_check(instance, rate=True)

    aggregator.assert_service_check(
        'tenable_sc.can_connect', 0, tags=[f'sc_host:{instance["url"].split("//", 1)[1].split(":", 1)[0]}']
    )
    aggregator.assert_metric('tenable_sc.api.up', value=1)
    aggregator.assert_metric('tenable_sc.findings.submitted', at_least=1)
