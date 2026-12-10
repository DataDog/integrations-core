# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import pytest

from datadog_checks.dev.utils import get_metadata_metrics

from . import common
from .common import DOGBASE_PROTOCOL_VERSION


@pytest.mark.e2e
def test_check(dd_agent_check, instance):
    aggregator = dd_agent_check(instance, rate=True)
    server_tag = 'server:{}'.format(instance['server'])
    port_tag = 'port:{}'.format(instance['port'])
    db_instance_tag = 'database_instance:{}:{}:default'.format(instance['server'], instance['port'])

    for metric in common.get_metrics(DOGBASE_PROTOCOL_VERSION):
        aggregator.assert_metric_has_tags(
            metric, [port_tag, server_tag, 'db:default', 'foo:bar', db_instance_tag], at_least=1
        )
        # database_hostname is the resolved agent hostname; exact value varies by environment
        aggregator.assert_metric_has_tag_prefix(metric, 'database_hostname', at_least=1)

    for metric in common.get_optional_metrics(DOGBASE_PROTOCOL_VERSION):
        aggregator.assert_metric(metric, at_least=0)

    aggregator.assert_metric('dogbase.can_connect', value=1, at_least=1)
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())
