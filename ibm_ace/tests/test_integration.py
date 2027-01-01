# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import subprocess
import threading

import pymqi
import pytest

from datadog_checks.base.constants import ServiceCheck
from datadog_checks.dev.utils import get_metadata_metrics

from .common import skip_windows_ci

pytestmark = [skip_windows_ci, pytest.mark.integration]


@pytest.mark.usefixtures('dd_environment')
def test(dd_run_check, aggregator, instance, global_tags):
    from datadog_checks.ibm_ace import IbmAceCheck

    check = IbmAceCheck('ibm_ace', {}, [instance])
    dd_run_check(check)

    for subscription_type, num_messages in (('resource_statistics', 1), ('message_flows', 2)):
        tags = [f'subscription:{subscription_type}', *global_tags]
        aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.OK, tags=tags)
        aggregator.assert_metric('ibm_ace.messages.current', num_messages, tags=tags)

    metadata_metrics = get_metadata_metrics()
    for metric in metadata_metrics:
        aggregator.assert_metric(metric, at_least=0)

    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(metadata_metrics, check_metric_type=False)


@pytest.mark.usefixtures('dd_environment')
def test_without_extra_tags(dd_run_check, aggregator, instance):
    # A copy: `instance` is shared by the whole session.
    instance = {key: value for key, value in instance.items() if key != 'tags'}

    tags = [f'mq_server:{instance["mq_server"]}', f'mq_port:{instance["mq_port"]}']

    from datadog_checks.ibm_ace import IbmAceCheck

    check = IbmAceCheck('ibm_ace', {}, [instance])
    dd_run_check(check)

    for subscription_type, num_messages in (('resource_statistics', 1), ('message_flows', 2)):
        local_tags = [f'subscription:{subscription_type}', *tags]
        aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.OK, tags=local_tags)
        aggregator.assert_metric('ibm_ace.messages.current', num_messages, tags=local_tags)

    metadata_metrics = get_metadata_metrics()
    for metric in metadata_metrics:
        aggregator.assert_metric(metric, at_least=0)

    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(metadata_metrics, check_metric_type=False)


@pytest.mark.usefixtures('dd_environment')
def test_new_subscription_receives_retained_snapshots(dd_run_check, instance):
    from datadog_checks.ibm_ace import IbmAceCheck

    # Make sure ACE has published snapshots, then subscribe again from scratch.
    dd_run_check(IbmAceCheck('ibm_ace', {}, [{**instance, 'resource_statistics': False}]))

    check = IbmAceCheck('ibm_ace', {}, [{**instance, 'resource_statistics': False}])
    check.load_configuration_models()
    check.initialize_config()
    check.set_up_subscriptions()
    (subscription,) = check._subscriptions
    try:
        # MQ delivers retained publications when the subscription is created, before any new one.
        message = pymqi.MessageHandle(check.queue_manager)
        options = pymqi.GMO(
            Version=pymqi.CMQC.MQGMO_VERSION_4,
            Options=pymqi.CMQC.MQGMO_NO_SYNCPOINT + pymqi.CMQC.MQGMO_NO_WAIT + pymqi.CMQC.MQGMO_PROPERTIES_IN_HANDLE,
            MsgHandle=message.msg_handle,
        )
        payload = subscription.sub.get(check.config.max_message_length, pymqi.md(), options)

        assert message.properties.get(b'MQIsRetained', property_type=pymqi.CMQC.MQTYPE_BOOLEAN)
        assert subscription.parse_message(payload)['WMQIStatisticsAccounting']['MessageFlow']
    finally:
        check.disconnect()


@pytest.mark.usefixtures('dd_environment')
def test_persistent_connection_works_from_any_thread(aggregator, instance, global_tags):
    # The Agent may run each check run on a different OS thread, and an MQ handle can be bound to the thread that
    # created it.
    from datadog_checks.ibm_ace import IbmAceCheck

    check = IbmAceCheck('ibm_ace', {}, [{**instance, 'resource_statistics': False, 'persist_connections': True}])
    errors = []
    first_run_done = threading.Event()
    release_first_thread = threading.Event()

    def first_run():
        errors.append(check.run())
        first_run_done.set()
        # Stay alive, so that the second run cannot get this thread back.
        release_first_thread.wait(120)

    first_thread = threading.Thread(target=first_run)
    first_thread.start()
    try:
        assert first_run_done.wait(120)
        connection = check._queue_manager

        second_thread = threading.Thread(target=lambda: errors.append(check.run()))
        second_thread.start()
        second_thread.join(120)

        assert check._queue_manager is connection
    finally:
        release_first_thread.set()
        first_thread.join(120)
        check.cancel()

    assert errors == ['', '']
    tags = ['subscription:message_flows', *global_tags]
    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.OK, tags=tags, count=2)
    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.CRITICAL, count=0)


def test_critical_service_check(dd_agent_check, instance, global_tags):
    try:
        aggregator = dd_agent_check(instance)
        for subscription_type in ('resource_statistics', 'message_flows'):
            tags = [f'subscription:{subscription_type}', *global_tags]
            aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.CRITICAL, tags=tags)
    finally:
        subprocess.check_call(['docker', 'start', 'ibm-ace-mq'])
