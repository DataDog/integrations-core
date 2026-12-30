# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import os
import threading
from collections.abc import Iterator
from unittest import mock

import pymqi
import pytest

from datadog_checks.base.constants import ServiceCheck
from datadog_checks.ibm_ace.check import IbmAceCheck
from datadog_checks.ibm_ace.resources import get_resource
from datadog_checks.ibm_ace.subscription import (
    FlowMonitoringSubscription,
    ResourceStatisticsSubscription,
    Subscription,
)

from .common import HERE

NO_MSG_AVAILABLE = pymqi.MQMIError(pymqi.CMQC.MQCC_FAILED, pymqi.CMQC.MQRC_NO_MSG_AVAILABLE)
CONNECTION_BROKEN = pymqi.MQMIError(pymqi.CMQC.MQCC_FAILED, pymqi.CMQC.MQRC_CONNECTION_BROKEN)


def test_flow_monitoring_subscription(instance, global_tags):
    check = IbmAceCheck('ibm_ace', {}, [instance])
    flow_monitoring_subscription = FlowMonitoringSubscription(check, global_tags)
    mock_payload = b'{"object": "value"}'
    mock_message = {
        'WMQIStatisticsAccounting': {
            'RecordType': 'SnapShot',
            'RecordCode': 'SnapShot',
            'MessageFlow': {
                'BrokerLabel': 'integration_server',
                'BrokerUUID': '',
                'ExecutionGroupName': 'ACESERVER',
                'MessageFlowName': 'Caller',
                'ApplicationName': 'CallHTTPSEcho',
            },
        }
    }
    assert flow_monitoring_subscription.parse_message(mock_payload) == {'object': 'value'}
    assert flow_monitoring_subscription.get_message_id(mock_message) == (
        'integration_server',
        'ACESERVER',
        'Caller',
        'CallHTTPSEcho',
        None,
    )


def test_resource_statistics_subscription(instance, global_tags):
    check = IbmAceCheck('ibm_ace', {}, [instance])
    resource_statistics_subscription = ResourceStatisticsSubscription(check, global_tags)
    mock_message = {
        'ResourceStatistics': {
            'brokerLabel': 'integration_server',
            'brokerUUID': '',
            'executionGroupName': 'ACESERVER',
            'executionGroupUUID': '00000000-0000-0000-0000-000000000000',
        }
    }

    assert resource_statistics_subscription.get_message_id(mock_message) == ('integration_server', 'ACESERVER')


def test_truncated_message_given_oversized_payload_skips_without_critical(instance, global_tags):
    from unittest.mock import MagicMock, PropertyMock, patch

    import pymqi

    from datadog_checks.base.constants import ServiceCheck

    mock_config = MagicMock()
    mock_config.max_message_length = 65536

    check = IbmAceCheck('ibm_ace', {}, [instance])
    check.log = MagicMock()
    check.service_check = MagicMock()
    check.gauge = MagicMock()

    sub = ResourceStatisticsSubscription(check, global_tags)

    truncation_error = pymqi.MQMIError(pymqi.CMQC.MQCC_FAILED, pymqi.CMQC.MQRC_TRUNCATED_MSG_FAILED)

    mock_sub = MagicMock()
    mock_sub.get.side_effect = truncation_error

    with (
        patch.object(type(check), 'config', new_callable=PropertyMock, return_value=mock_config),
        patch.object(type(sub), 'sub', new_callable=PropertyMock, return_value=mock_sub),
    ):
        messages = sub.get_latest_messages()

    assert messages == []
    check.log.warning.assert_any_call(
        'Message on subscription %s exceeded %d-byte buffer and was skipped. '
        'Increase max_message_length in the integration configuration.',
        'resource_statistics',
        65536,
    )
    check.log.error.assert_not_called()

    sc_calls = [c for c in check.service_check.call_args_list if c[0][0] == 'mq.subscription']
    assert len(sc_calls) == 1
    assert sc_calls[0][0][1] == ServiceCheck.WARNING


def test_non_truncation_error_given_connection_broken_returns_critical(instance, global_tags):
    from unittest.mock import MagicMock, PropertyMock, patch

    import pymqi

    from datadog_checks.base.constants import ServiceCheck

    mock_config = MagicMock()
    mock_config.max_message_length = 65536

    check = IbmAceCheck('ibm_ace', {}, [instance])
    check.log = MagicMock()
    check.service_check = MagicMock()
    check.gauge = MagicMock()

    sub = ResourceStatisticsSubscription(check, global_tags)

    connection_error = pymqi.MQMIError(pymqi.CMQC.MQCC_FAILED, pymqi.CMQC.MQRC_CONNECTION_BROKEN)

    mock_sub = MagicMock()
    mock_sub.get.side_effect = connection_error

    with (
        patch.object(type(check), 'config', new_callable=PropertyMock, return_value=mock_config),
        patch.object(type(sub), 'sub', new_callable=PropertyMock, return_value=mock_sub),
        patch.object(sub, '_get_elapsed_time', return_value=25),
        pytest.raises(pymqi.MQMIError) as excinfo,
    ):
        sub.collect()

    # The broken connection must reach the check so that it reconnects, instead of being swallowed.
    assert excinfo.value is connection_error
    check.log.error.assert_called_once()

    sc_calls = [c for c in check.service_check.call_args_list if c[0][0] == 'mq.subscription']
    assert len(sc_calls) == 1
    assert sc_calls[0][0][1] == ServiceCheck.CRITICAL


def test_parse_tags_with_name():
    resource = get_resource('JDBCConnectionPools')
    metric_data = {'name': 'MyDataSource', 'NameOfJDBCProvider': 'Oracle'}

    tags = resource.parse_tags(['mq_server:x'], metric_data)

    assert tags == ['group:MyDataSource', 'mq_server:x', 'jdbc_provider:Oracle']


def test_parse_tags_without_name():
    # ACE can omit `name`; this must not raise.
    resource = get_resource('JDBCConnectionPools')
    metric_data = {'NameOfJDBCProvider': 'Oracle'}

    tags = resource.parse_tags(['mq_server:x'], metric_data)

    assert tags == ['mq_server:x', 'jdbc_provider:Oracle']


def test_collect_survives_malformed_resource_identifier(instance, global_tags, caplog):
    # ACE 12.0.9 payload where repeated `resourceIdentifier` entries
    # have their `name` key replaced with an empty string. Must not crash.
    import logging
    from unittest.mock import MagicMock, PropertyMock, patch

    caplog.set_level(logging.DEBUG)

    fixture_path = os.path.join(HERE, 'fixtures', 'resource_statistics_malformed_jdbc.json')
    with open(fixture_path, 'rb') as f:
        payload = f.read()

    mock_config = MagicMock()
    mock_config.max_message_length = 65536

    check = IbmAceCheck('ibm_ace', {}, [instance])
    check.gauge = MagicMock()
    check.count = MagicMock()
    check.service_check = MagicMock()

    sub = ResourceStatisticsSubscription(check, global_tags)

    mock_sub = MagicMock()
    mock_sub.get.side_effect = [payload, NO_MSG_AVAILABLE]

    with (
        patch.object(type(check), 'config', new_callable=PropertyMock, return_value=mock_config),
        patch.object(type(sub), 'sub', new_callable=PropertyMock, return_value=mock_sub),
        patch.object(sub, '_get_elapsed_time', return_value=25),
    ):
        sub.collect()  # must not raise

    submitted = check.count.call_args_list + check.gauge.call_args_list
    submitted_metrics = {c.args[0] for c in submitted}

    # `self.check.count`/`.gauge` are mocked directly, so the `ibm_ace.` namespace
    # prefix (normally applied inside AgentCheck.count/gauge) isn't present here.
    assert 'JDBCConnectionPools.CumulativeRequests' in submitted_metrics
    # The malformed entries' empty-string key must never become a metric name.
    assert not any(c.args[0].endswith('.') for c in submitted)

    # The well-formed entry still gets its `group` tag; the malformed ones don't.
    well_formed_call = next(
        c for c in submitted if 'jdbc_provider:jdbc_DataSourceA' in c.kwargs['tags'] and c.args[1] == 891
    )
    assert any(tag.startswith('group:') for tag in well_formed_call.kwargs['tags'])

    malformed_calls = [c for c in submitted if 'jdbc_provider:jdbc_DataSourceB' in c.kwargs['tags']]
    assert malformed_calls
    assert not any(tag.startswith('group:') for c in malformed_calls for tag in c.kwargs['tags'])

    # The fixture has two malformed entries; each is logged at debug level when skipped.
    skip_lines = [r for r in caplog.records if 'Skipping resourceIdentifier entry with malformed key' in r.message]
    assert len(skip_lines) == 2
    for record in skip_lines:
        assert record.levelname == 'DEBUG'
        assert 'JDBCConnectionPools' in record.message
        assert "value='summary0'" in record.message


def flow_payload(
    start_time: str, end_time: str, total_input_messages: int, maximum_elapsed_time: int, **fields: object
) -> bytes:
    statistics = {
        'WMQIStatisticsAccounting': {
            'RecordType': 'SnapShot',
            'RecordCode': 'SnapShot',
            'MessageFlow': {
                'BrokerLabel': 'node',
                'ExecutionGroupName': 'server',
                'MessageFlowName': 'flow',
                'ApplicationName': 'app',
                'AccountingOrigin': 'Anonymous',
                'StartDate': '2026-12-28',
                'StartTime': start_time,
                'EndDate': '2026-12-28',
                'EndTime': end_time,
                'TotalInputMessages': total_input_messages,
                'MaximumElapsedTime': maximum_elapsed_time,
                **fields,
            },
        }
    }
    # Real publications carry an MQRFH2 header before the JSON.
    return b'RFH \x02\x00\x00\x00MQSTR   ' + json.dumps(statistics).encode('utf-8')


FIRST_SNAPSHOT = flow_payload('14:00:00.000000', '14:00:20.000000', 8, 10)
SECOND_SNAPSHOT = flow_payload('14:00:20.000000', '14:00:40.000000', 5, 30)
WITHOUT_TIMES = {'StartTime': None, 'EndTime': None}


@pytest.fixture
def mq(datadog_agent) -> Iterator[mock.Mock]:
    """Replace the MQ client with mocks. By default no message is available. The persistent cache starts empty."""
    with (
        mock.patch('pymqi.QueueManager') as queue_manager_class,
        mock.patch('pymqi.Subscription') as subscription_class,
    ):
        subscription_class.return_value.get.side_effect = NO_MSG_AVAILABLE
        yield mock.Mock(QueueManager=queue_manager_class, Subscription=subscription_class)


@pytest.fixture
def budget_spent() -> Iterator[None]:
    """Make every run start with its time budget already spent, so that runs do not wait."""
    with mock.patch.object(Subscription, '_get_elapsed_time', return_value=25):
        yield


@pytest.fixture
def clock(mq: mock.Mock) -> Iterator[mock.Mock]:
    """
    A fake clock for the collection window. Reads return what `clock.queue` holds, then find no message after waiting
    for as long as they are allowed to. `clock.wait_intervals` records how long each read was allowed to wait.
    """
    clock = mock.Mock(now=1000.0, wait_intervals=[], queue=[])

    def get(max_length, md, gmo):
        clock.wait_intervals.append(gmo['WaitInterval'])
        if clock.queue:
            message = clock.queue.pop(0)
            if isinstance(message, Exception):
                raise message
            return message
        clock.now += gmo['WaitInterval'] / 1000
        raise NO_MSG_AVAILABLE

    mq.Subscription.return_value.get.side_effect = get
    with (
        mock.patch('datadog_checks.ibm_ace.subscription.get_timestamp', side_effect=lambda: clock.now),
        mock.patch('datadog_checks.ibm_ace.subscription.monotonic', side_effect=lambda: clock.now),
    ):
        yield clock


def flows_check(instance: dict, **options: object) -> IbmAceCheck:
    return IbmAceCheck('ibm_ace', {}, [{**instance, 'resource_statistics': False, **options}])


@pytest.mark.usefixtures('budget_spent')
def test_subscription_uses_sub_level_1(dd_run_check, mq, instance):
    check = flows_check(instance)
    dd_run_check(check)

    (call,) = mq.Subscription.return_value.sub.call_args_list
    sub_desc = call.kwargs['sub_desc']
    assert sub_desc['SubLevel'] == 1
    assert sub_desc['Options'] == (
        pymqi.CMQC.MQSO_CREATE + pymqi.CMQC.MQSO_RESUME + pymqi.CMQC.MQSO_NON_DURABLE + pymqi.CMQC.MQSO_MANAGED
    )
    subscription = check._subscriptions[0]
    assert sub_desc.get_vs('SubName') == subscription.name.encode('utf-8')
    assert sub_desc.get_vs('ObjectString') == FlowMonitoringSubscription.TOPIC_STRING.encode('utf-8')


@pytest.mark.usefixtures('budget_spent')
def test_connection_handle_is_not_bound_to_a_thread(dd_run_check, mq, instance):
    dd_run_check(flows_check(instance))

    (call,) = mq.QueueManager.return_value.connect_with_options.call_args_list
    assert call.kwargs['opts'] == pymqi.CMQC.MQCNO_HANDLE_SHARE_BLOCK


@pytest.mark.usefixtures('budget_spent')
@pytest.mark.parametrize(
    'first_snapshot, second_snapshot',
    [
        pytest.param(FIRST_SNAPSHOT, SECOND_SNAPSHOT, id='with interval times'),
        pytest.param(
            flow_payload('', '', 8, 10, **WITHOUT_TIMES),
            flow_payload('', '', 5, 30, **WITHOUT_TIMES),
            id='without interval times',
        ),
    ],
)
def test_snapshot_received_again_is_submitted_once(
    dd_run_check, aggregator, mq, instance, global_tags, first_snapshot, second_snapshot
):
    # A new subscription is sent the retained copy of the last snapshot, which the previous run already submitted.
    check = flows_check(instance)
    get = mq.Subscription.return_value.get
    tags = ['subscription:message_flows', *global_tags]

    get.side_effect = [first_snapshot, NO_MSG_AVAILABLE]
    dd_run_check(check)
    get.side_effect = [first_snapshot, NO_MSG_AVAILABLE]
    dd_run_check(check)

    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=8, count=1)
    # Receiving only already-submitted snapshots still means the publications were found.
    aggregator.assert_metric('ibm_ace.messages.current', value=1, tags=tags, count=2)
    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.OK, tags=tags, count=2)
    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.WARNING, count=0)

    aggregator.reset()
    get.side_effect = [second_snapshot, NO_MSG_AVAILABLE]
    dd_run_check(check)

    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=5, count=1)


@pytest.mark.usefixtures('budget_spent')
def test_snapshot_received_again_by_a_new_check_instance_is_submitted_once(dd_run_check, aggregator, mq, instance):
    # After an Agent restart, or on every run with `process_isolation`, a new instance receives the retained copy.
    get = mq.Subscription.return_value.get

    for _ in range(2):
        get.side_effect = [FIRST_SNAPSHOT, NO_MSG_AVAILABLE]
        dd_run_check(flows_check(instance))

    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=8, count=1)


def test_new_check_instance_keeps_the_freshness_of_the_previous_one(
    dd_run_check, aggregator, clock, instance, global_tags
):
    # With `process_isolation`, every run is a new instance, which may only receive the retained copy.
    tags = ['subscription:message_flows', *global_tags]
    clock.queue.append(FIRST_SNAPSHOT)
    dd_run_check(flows_check(instance))

    clock.now += 25
    clock.queue.append(FIRST_SNAPSHOT)
    aggregator.reset()
    dd_run_check(flows_check(instance))

    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.OK, tags=tags, count=1)


@pytest.mark.usefixtures('budget_spent')
def test_snapshot_after_the_clock_goes_back_is_submitted(dd_run_check, aggregator, mq, instance):
    # Snapshot times are the integration node's local time, which goes back an hour when daylight saving time ends.
    check = flows_check(instance)
    get = mq.Subscription.return_value.get

    get.side_effect = [FIRST_SNAPSHOT, NO_MSG_AVAILABLE]
    dd_run_check(check)
    get.side_effect = [flow_payload('13:00:20.000000', '13:00:40.000000', 5, 30), NO_MSG_AVAILABLE]
    dd_run_check(check)

    values = [metric.value for metric in aggregator.metrics('ibm_ace.MessageFlow.TotalInputMessages')]
    assert values == [8, 5]


@pytest.mark.parametrize(
    'later_messages',
    [
        # A fresh subscription keeps receiving the retained copy of the last snapshot after ACE stops publishing.
        pytest.param([FIRST_SNAPSHOT], id='old snapshot'),
        # A run can end just before a publication.
        pytest.param([], id='nothing'),
    ],
)
def test_no_new_snapshot_for_a_while_is_reported(
    dd_run_check, aggregator, clock, instance, global_tags, later_messages
):
    check = flows_check(instance)
    tags = ['subscription:message_flows', *global_tags]

    for seconds_later, status in ((0, ServiceCheck.OK), (25, ServiceCheck.OK), (40, ServiceCheck.WARNING)):
        clock.now += seconds_later
        clock.queue.extend([FIRST_SNAPSHOT] if seconds_later == 0 else later_messages)
        aggregator.reset()
        dd_run_check(check)

        aggregator.assert_service_check('ibm_ace.mq.subscription', status, tags=tags, count=1)


@pytest.mark.usefixtures('budget_spent')
def test_oversized_message_does_not_stop_the_read(dd_run_check, aggregator, mq, instance, global_tags):
    # A retained publication that is too large would otherwise be the first message of every new subscription.
    mq.Subscription.return_value.get.side_effect = [
        # With MQGMO_ACCEPT_TRUNCATED_MSG, MQ removes the message it could not return whole.
        pymqi.MQMIError(pymqi.CMQC.MQCC_WARNING, pymqi.CMQC.MQRC_TRUNCATED_MSG_ACCEPTED),
        FIRST_SNAPSHOT,
        NO_MSG_AVAILABLE,
    ]
    dd_run_check(flows_check(instance))

    first_read = mq.Subscription.return_value.get.call_args_list[0]
    assert first_read.args[2]['Options'] & pymqi.CMQC.MQGMO_ACCEPT_TRUNCATED_MSG
    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=8, count=1)
    tags = ['subscription:message_flows', *global_tags]
    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.WARNING, tags=tags, count=1)


@pytest.mark.usefixtures('budget_spent')
def test_snapshot_that_cannot_be_submitted_does_not_stop_the_others(dd_run_check, aggregator, mq, instance):
    # A retained snapshot comes back on every new subscription, so it would otherwise stop the others on every run.
    broken = flow_payload('14:00:00.000000', '14:00:20.000000', 1, 1, MessageFlowName='broken', TotalElapsedTime='x')
    check = flows_check(instance)
    check.log = mock.MagicMock()
    get = mq.Subscription.return_value.get

    get.side_effect = [broken, FIRST_SNAPSHOT, NO_MSG_AVAILABLE]
    with pytest.raises(Exception, match='unsupported operand'):
        dd_run_check(check)
    get.side_effect = [broken, FIRST_SNAPSHOT, NO_MSG_AVAILABLE]
    dd_run_check(check)

    metrics = aggregator.metrics('ibm_ace.MessageFlow.TotalInputMessages')
    assert [metric.value for metric in metrics if 'message_flow:flow' in metric.tags] == [8]
    check.log.error.assert_called_once()


@pytest.mark.usefixtures('budget_spent')
def test_queued_messages_are_read_after_the_time_budget(dd_run_check, aggregator, clock, instance):
    # With `persist_connections: true`, messages published between runs wait on the subscription's queue.
    check = flows_check(instance, persist_connections=True)
    dd_run_check(check)

    clock.wait_intervals.clear()
    clock.queue.extend([FIRST_SNAPSHOT, SECOND_SNAPSHOT])
    dd_run_check(check)

    assert clock.wait_intervals == [0, 0, 0]
    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=13, count=1)


@pytest.mark.parametrize(
    'persist_connections, queued, subscribe_seconds, wait_intervals',
    [
        pytest.param(False, [], 0, [2000], id='new subscription'),
        pytest.param(False, [FIRST_SNAPSHOT], 0, [2000, 2000], id='new subscription with a retained snapshot'),
        pytest.param(False, [], 3, [2000], id='new subscription that takes long to open'),
        pytest.param(True, [], 0, [0], id='existing subscription'),
    ],
)
def test_new_subscription_waits_for_publications(
    dd_run_check, mq, clock, instance, persist_connections, queued, subscribe_seconds, wait_intervals
):
    # When a run starts after its budget is spent, a subscription opened by that run only has the retained snapshots
    # queued, so it still needs a moment to receive what is being published.
    check = flows_check(instance, persist_connections=persist_connections)
    dd_run_check(check)

    clock.now += 40
    clock.wait_intervals.clear()
    clock.queue.extend(queued)
    mq.Subscription.return_value.sub.side_effect = lambda **kwargs: setattr(clock, 'now', clock.now + subscribe_seconds)
    dd_run_check(check)

    assert clock.wait_intervals == wait_intervals


@pytest.mark.usefixtures('budget_spent')
def test_reading_queued_messages_is_bounded(dd_run_check, mq, instance):
    now = [1000.0]

    def get(max_length, md, gmo):
        # Each read takes a second, and there is always another message.
        now[0] += 1
        return FIRST_SNAPSHOT

    mq.Subscription.return_value.get.side_effect = get
    with (
        mock.patch('datadog_checks.ibm_ace.subscription.monotonic', side_effect=lambda: now[0]),
        mock.patch('datadog_checks.ibm_ace.subscription.MAX_DRAIN_SECONDS', 3),
    ):
        dd_run_check(flows_check(instance))

    assert mq.Subscription.return_value.get.call_count == 3


@pytest.mark.parametrize(
    'reason',
    [
        pytest.param(pymqi.CMQC.MQRC_HCONN_ERROR, id='hconn error'),
        pytest.param(pymqi.CMQC.MQRC_CONNECTION_BROKEN, id='connection broken'),
    ],
)
def test_unusable_connection_is_replaced_on_the_next_run(dd_run_check, aggregator, mq, clock, instance, reason):
    check = flows_check(instance, persist_connections=True)

    clock.queue.append(pymqi.MQMIError(pymqi.CMQC.MQCC_FAILED, reason))
    with pytest.raises(Exception, match=str(reason)):
        dd_run_check(check)

    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.CRITICAL, count=1)

    clock.now += 15
    clock.wait_intervals.clear()
    dd_run_check(check)

    assert mq.QueueManager.return_value.connect_with_options.call_count == 2
    assert mq.Subscription.return_value.sub.call_count == 2
    # Like the first run after a connection, the first run after a reconnection collects a full window.
    assert clock.wait_intervals[0] == 20000


@pytest.mark.usefixtures('budget_spent')
def test_snapshots_read_before_a_connection_error_are_submitted(dd_run_check, aggregator, mq, instance):
    # Reads remove messages from the queue, so they cannot be read again after reconnecting.
    connection_broken = pymqi.MQMIError(pymqi.CMQC.MQCC_FAILED, pymqi.CMQC.MQRC_CONNECTION_BROKEN)
    mq.Subscription.return_value.get.side_effect = [FIRST_SNAPSHOT, connection_broken]

    with pytest.raises(Exception, match='2009'):
        dd_run_check(flows_check(instance))

    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=8, count=1)


@pytest.mark.usefixtures('budget_spent')
@pytest.mark.parametrize(
    'reads',
    [
        # Resource statistics, read first, lose the connection: message flows cannot be collected either.
        pytest.param([CONNECTION_BROKEN], id='before the other subscription runs'),
        # Resource statistics read nothing, then message flows lose the connection both use.
        pytest.param([NO_MSG_AVAILABLE, CONNECTION_BROKEN], id='after the other subscription ran'),
    ],
)
def test_all_subscriptions_report_a_lost_connection(dd_run_check, aggregator, mq, instance, global_tags, reads):
    mq.Subscription.return_value.get.side_effect = [*reads, CONNECTION_BROKEN]

    with pytest.raises(Exception, match='2009'):
        dd_run_check(IbmAceCheck('ibm_ace', {}, [instance]))

    for subscription_type in ('resource_statistics', 'message_flows'):
        tags = [f'subscription:{subscription_type}', *global_tags]
        aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.CRITICAL, tags=tags, count=1)


@pytest.mark.usefixtures('budget_spent')
@pytest.mark.parametrize('field', ['ApplicationName', 'AccountingOrigin'])
def test_snapshots_of_different_sources_are_kept_apart(dd_run_check, aggregator, mq, instance, field):
    # Same flow name and interval, but a different source, with its own tags.
    other_source = flow_payload('14:00:00.000000', '14:00:20.000000', 5, 30, **{field: 'other'})
    mq.Subscription.return_value.get.side_effect = [FIRST_SNAPSHOT, other_source, NO_MSG_AVAILABLE]

    dd_run_check(flows_check(instance))

    values = sorted(metric.value for metric in aggregator.metrics('ibm_ace.MessageFlow.TotalInputMessages'))
    assert values == [5, 8]


@pytest.mark.usefixtures('budget_spent')
def test_disconnect_drops_the_connection_when_closing_fails(dd_run_check, mq, instance):
    check = flows_check(instance, persist_connections=True)
    dd_run_check(check)

    connection_broken = pymqi.MQMIError(pymqi.CMQC.MQCC_FAILED, pymqi.CMQC.MQRC_CONNECTION_BROKEN)
    mq.Subscription.return_value.close.side_effect = connection_broken
    mq.QueueManager.return_value.disconnect.side_effect = connection_broken
    check.disconnect()

    dd_run_check(check)

    assert mq.QueueManager.return_value.connect_with_options.call_count == 2
    assert mq.Subscription.return_value.sub.call_count == 2


def test_run_continues_the_collection_window_of_the_previous_run(dd_run_check, clock, instance):
    # With `persist_connections: false` the subscription is closed after each run. The next run must still only
    # read for what is left of the 20 s window that started when the previous run ended, not for a full new one.
    check = flows_check(instance)

    dd_run_check(check)
    clock.now += 15
    clock.wait_intervals.clear()
    dd_run_check(check)

    assert clock.wait_intervals[0] == 5000


@pytest.mark.usefixtures('budget_spent')
def test_cancel_during_a_run_does_not_wait_for_it(mq, instance):
    # With a shared connection handle, closing it waits for a read in progress on another thread.
    check = flows_check(instance, persist_connections=True)
    reading = threading.Event()
    release = threading.Event()

    def get(max_length, md, gmo):
        reading.set()
        release.wait(5)
        raise NO_MSG_AVAILABLE

    mq.Subscription.return_value.get.side_effect = get
    run = threading.Thread(target=check.run)
    run.start()
    try:
        assert reading.wait(5)
        check.cancel()
        mq.QueueManager.return_value.disconnect.assert_not_called()
    finally:
        release.set()
        run.join(5)

    # The run closes the connection itself once it ends.
    mq.QueueManager.return_value.disconnect.assert_called_once()


def test_run_after_cancel_does_not_use_the_connection(dd_run_check, mq, instance):
    check = flows_check(instance)
    check.cancel()

    dd_run_check(check)

    mq.QueueManager.return_value.connect_with_options.assert_not_called()


def test_snapshot_that_cannot_be_submitted_is_not_fresh_statistics(
    dd_run_check, aggregator, clock, instance, global_tags
):
    broken = flow_payload('14:00:00.000000', '14:00:20.000000', 1, 1, TotalElapsedTime='x')
    check = flows_check(instance)
    tags = ['subscription:message_flows', *global_tags]

    clock.queue.append(broken)
    with pytest.raises(Exception, match='unsupported operand'):
        dd_run_check(check)

    # Only its retained copy is received next.
    clock.now += 25
    clock.queue.append(broken)
    aggregator.reset()
    dd_run_check(check)

    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.WARNING, tags=tags, count=1)


@pytest.mark.usefixtures('budget_spent')
def test_resource_snapshots_without_interval_times_are_not_deduplicated(dd_run_check, mq, instance):
    # The resource topic is not retained, so an identical snapshot is a new publication with unchanged values.
    with open(os.path.join(HERE, 'fixtures', 'resource_statistics_malformed_jdbc.json'), 'rb') as f:
        payload = f.read()
    check = IbmAceCheck('ibm_ace', {}, [{**instance, 'message_flows': False}])
    check.gauge = mock.MagicMock()
    submitted_per_run = []

    for _ in range(2):
        check.count = mock.MagicMock()
        mq.Subscription.return_value.get.side_effect = [payload, NO_MSG_AVAILABLE]
        dd_run_check(check)
        submitted_per_run.append(check.count.call_args_list)

    assert submitted_per_run[0]
    assert submitted_per_run[1] == submitted_per_run[0]


@pytest.mark.usefixtures('budget_spent')
def test_slow_subscription_open_does_not_shorten_the_read_of_queued_messages(
    dd_run_check, aggregator, mq, clock, instance
):
    check = flows_check(instance)
    mq.Subscription.return_value.sub.side_effect = lambda **kwargs: setattr(clock, 'now', clock.now + 10)
    clock.queue.extend([FIRST_SNAPSHOT, SECOND_SNAPSHOT])

    dd_run_check(check)

    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=13, count=1)


def resource_payload(end_time: str, requests: int, pool_size: int, gc_seconds: int, gc_collections: int) -> bytes:
    statistics = {
        'ResourceStatistics': {
            'brokerLabel': 'node',
            'executionGroupName': 'server',
            'startDate': '2026-12-28',
            'startTime': '14:00:00',
            'endDate': '2026-12-28',
            'endTime': end_time,
            'ResourceType': [
                {
                    'name': 'JDBCConnectionPools',
                    'resourceIdentifier': [
                        {'name': 'pool', 'CumulativeRequests': requests, 'ActualSizeOfPool': pool_size},
                    ],
                },
                {
                    'name': 'JVM',
                    'resourceIdentifier': [
                        {
                            'name': 'summary',
                            'CumulativeGCTimeInSeconds': gc_seconds,
                            'CumulativeNumberOfGCCollections': gc_collections,
                        },
                    ],
                },
            ],
        }
    }
    return json.dumps(statistics).encode('utf-8')


@pytest.mark.usefixtures('budget_spent')
def test_resource_snapshots_of_one_server_in_a_run_are_combined(dd_run_check, aggregator, mq, instance):
    # With `persist_connections: true`, several snapshots of a server can be queued.
    mq.Subscription.return_value.get.side_effect = [
        resource_payload('14:00:20', 8, 3, 10, 100),
        resource_payload('14:00:40', 5, 4, 12, 101),
        NO_MSG_AVAILABLE,
    ]
    dd_run_check(IbmAceCheck('ibm_ace', {}, [{**instance, 'message_flows': False}]))

    # Requests are counted per interval, so both snapshots' are added up.
    aggregator.assert_metric('ibm_ace.JDBCConnectionPools.CumulativeRequests', value=13, count=1)
    # The number of collections is a total since the integration server started: the newest is right.
    aggregator.assert_metric('ibm_ace.JVM.CumulativeNumberOfGCCollections', value=101, count=1)
    aggregator.assert_metric('ibm_ace.JDBCConnectionPools.ActualSizeOfPool', value=4, count=1)
    aggregator.assert_metric('ibm_ace.JVM.GCTime', count=1)


def jdbc_payload(end_time: str, requests_by_provider: list[tuple[str, int]], **fields: str) -> bytes:
    pools = [
        {**fields, 'NameOfJDBCProvider': provider, 'CumulativeRequests': requests}
        for provider, requests in requests_by_provider
    ]
    statistics = json.loads(resource_payload(end_time, 0, 0, 0, 0))
    statistics['ResourceStatistics']['ResourceType'] = [{'name': 'JDBCConnectionPools', 'resourceIdentifier': pools}]
    return json.dumps(statistics).encode('utf-8')


@pytest.mark.usefixtures('budget_spent')
@pytest.mark.parametrize(
    'fields',
    [
        pytest.param({'name': 'summary'}, id='same name'),
        pytest.param({}, id='without name'),
    ],
)
def test_resource_snapshots_are_combined_per_jdbc_provider(dd_run_check, aggregator, mq, instance, fields):
    # Pools of different providers can have the same name, or none, and the rows can come in any order.
    mq.Subscription.return_value.get.side_effect = [
        jdbc_payload('14:00:20', [('a', 8), ('b', 1)], **fields),
        jdbc_payload('14:00:40', [('b', 2), ('a', 2)], **fields),
        NO_MSG_AVAILABLE,
    ]
    dd_run_check(IbmAceCheck('ibm_ace', {}, [{**instance, 'message_flows': False}]))

    submitted = aggregator.metrics('ibm_ace.JDBCConnectionPools.CumulativeRequests')
    for provider, requests in (('a', 10), ('b', 3)):
        assert [metric.value for metric in submitted if f'jdbc_provider:{provider}' in metric.tags] == [requests]


@pytest.mark.usefixtures('budget_spent')
def test_snapshots_that_cannot_be_combined_do_not_stop_the_read(dd_run_check, aggregator, mq, instance):
    malformed = json.loads(resource_payload('14:00:40', 5, 4, 12, 101))
    malformed['ResourceStatistics']['ResourceType'][0]['resourceIdentifier'] = None
    other_server = json.loads(resource_payload('14:00:20', 3, 1, 1, 1))
    other_server['ResourceStatistics']['executionGroupName'] = 'other'
    mq.Subscription.return_value.get.side_effect = [
        resource_payload('14:00:20', 8, 3, 10, 100),
        json.dumps(malformed).encode('utf-8'),
        resource_payload('14:01:00', 5, 4, 12, 101),
        json.dumps(other_server).encode('utf-8'),
        NO_MSG_AVAILABLE,
    ]

    dd_run_check(IbmAceCheck('ibm_ace', {}, [{**instance, 'message_flows': False}]))

    # The malformed snapshot is skipped; the requests of the ones before and after it are kept.
    submitted = aggregator.metrics('ibm_ace.JDBCConnectionPools.CumulativeRequests')
    assert sorted(metric.value for metric in submitted if 'integration_server:server' in metric.tags) == [13]
    aggregator.assert_metric_has_tag('ibm_ace.JDBCConnectionPools.CumulativeRequests', 'integration_server:other')


@pytest.mark.usefixtures('budget_spent')
@pytest.mark.parametrize(
    'first_snapshot, second_snapshot',
    [
        pytest.param(FIRST_SNAPSHOT, SECOND_SNAPSHOT, id='numbers'),
        pytest.param(
            flow_payload('14:00:00.000000', '14:00:20.000000', '8', 10),
            flow_payload('14:00:20.000000', '14:00:40.000000', '5', 30),
            id='numeric strings',
        ),
        # Without interval times, snapshots cannot be told apart, so each one is taken as a separate interval.
        pytest.param(
            flow_payload('', '', 8, 10, **WITHOUT_TIMES),
            flow_payload('', '', 5, 30, **WITHOUT_TIMES),
            id='without interval times',
        ),
    ],
)
def test_snapshots_of_one_flow_in_a_run_are_combined(
    dd_run_check, aggregator, mq, instance, first_snapshot, second_snapshot
):
    mq.Subscription.return_value.get.side_effect = [first_snapshot, second_snapshot, NO_MSG_AVAILABLE]
    dd_run_check(flows_check(instance))

    # Counts cover the intervals of both snapshots; other gauges come from the newest one.
    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=13, count=1)
    aggregator.assert_metric('ibm_ace.MessageFlow.MaximumElapsedTime', value=30, count=1)


@pytest.mark.usefixtures('budget_spent')
def test_combined_snapshots_keep_the_extremes_of_every_interval(dd_run_check, aggregator, mq, instance):
    # The spike is in the earlier interval; the newest one received no input, so it has no meaningful minimum.
    mq.Subscription.return_value.get.side_effect = [
        flow_payload('14:00:00.000000', '14:00:20.000000', 8, 50, MinimumElapsedTime=2),
        flow_payload('14:00:20.000000', '14:00:40.000000', 0, 0, MinimumElapsedTime=0),
        NO_MSG_AVAILABLE,
    ]
    dd_run_check(flows_check(instance))

    aggregator.assert_metric('ibm_ace.MessageFlow.MaximumElapsedTime', value=50, count=1)
    aggregator.assert_metric('ibm_ace.MessageFlow.MinimumElapsedTime', value=2, count=1)


@pytest.mark.usefixtures('budget_spent')
@pytest.mark.parametrize(
    'unreadable',
    [
        pytest.param(b'{"WMQIStatisticsAccounting": {}}', id='missing fields'),
        pytest.param(
            flow_payload('14:00:00.000000', '14:00:20.000000', 1, 1, ApplicationName=['not', 'a', 'name']),
            id='unusable source',
        ),
    ],
)
def test_unreadable_message_does_not_stop_the_read(dd_run_check, aggregator, mq, instance, unreadable):
    # A retained copy of it would otherwise come first on every new subscription.
    mq.Subscription.return_value.get.side_effect = [unreadable, FIRST_SNAPSHOT, NO_MSG_AVAILABLE]

    dd_run_check(flows_check(instance))

    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=8, count=1)


@pytest.mark.usefixtures('budget_spent')
def test_unreadable_cache_does_not_stop_collection(dd_run_check, aggregator, mq, instance):
    # The cache key of a check is only known once it has run.
    previous_check = flows_check(instance)
    dd_run_check(previous_check)
    previous_check.write_persistent_cache('message_flows.submitted_snapshots', '{"submitted": [["not", "valid"]]}')
    mq.Subscription.return_value.get.side_effect = [FIRST_SNAPSHOT, NO_MSG_AVAILABLE]

    dd_run_check(flows_check(instance))

    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=8, count=1)


def test_retained_snapshot_is_never_submitted_again_while_it_is_received(dd_run_check, aggregator, clock, instance):
    # Its source may have stopped publishing long ago, but MQ still sends its retained copy to every new subscription.
    check = flows_check(instance)

    for _ in range(4):
        clock.queue.append(FIRST_SNAPSHOT)
        dd_run_check(check)
        clock.now += 12 * 60 * 60

    aggregator.assert_metric('ibm_ace.MessageFlow.TotalInputMessages', value=8, count=1)


def test_source_no_longer_received_is_forgotten(dd_run_check, aggregator, clock, instance):
    # A source that MQ has had nothing for in a day is forgotten, so its snapshot is submitted when it comes back, also
    # by a new check instance (after an Agent restart, or on every run with `process_isolation`).
    other_flow = flow_payload('14:00:00.000000', '14:00:20.000000', 1, 1, MessageFlowName='other')
    check = flows_check(instance)

    clock.queue.append(FIRST_SNAPSHOT)
    dd_run_check(check)
    clock.now += 25 * 60 * 60
    clock.queue.append(other_flow)
    dd_run_check(check)
    clock.queue.append(FIRST_SNAPSHOT)
    dd_run_check(flows_check(instance))

    submitted = aggregator.metrics('ibm_ace.MessageFlow.TotalInputMessages')
    assert [metric.value for metric in submitted if 'message_flow:flow' in metric.tags] == [8, 8]


def test_idle_source_on_an_open_subscription_is_not_forgotten(dd_run_check, aggregator, clock, instance):
    # With `persist_connections: true` the subscription stays open, so a flow that stopped publishing is not received
    # again until the subscription is replaced, when MQ sends its retained copy.
    other_flow = flow_payload('14:00:00.000000', '14:00:20.000000', 1, 1, MessageFlowName='other')
    check = flows_check(instance, persist_connections=True)

    clock.queue.append(FIRST_SNAPSHOT)
    dd_run_check(check)
    clock.now += 25 * 60 * 60
    clock.queue.append(other_flow)
    dd_run_check(check)
    check.disconnect()
    clock.queue.append(FIRST_SNAPSHOT)
    dd_run_check(check)

    submitted = aggregator.metrics('ibm_ace.MessageFlow.TotalInputMessages')
    assert [metric.value for metric in submitted if 'message_flow:flow' in metric.tags] == [8]


def test_cache_is_rewritten_only_when_it_changes_or_hourly(dd_run_check, clock, instance):
    # Every new subscription receives the retained copy of every flow, which leaves nothing to save but when it was
    # last received.
    check = flows_check(instance)
    writes = []

    with mock.patch.object(check, 'write_persistent_cache', wraps=check.write_persistent_cache) as write:
        for snapshot, elapsed in (
            (FIRST_SNAPSHOT, 0),
            (FIRST_SNAPSHOT, 15),
            (FIRST_SNAPSHOT, 60 * 60),
            (SECOND_SNAPSHOT, 15),
        ):
            clock.now += elapsed
            clock.queue.append(snapshot)
            dd_run_check(check)
            writes.append(write.call_count)

    assert writes == [1, 1, 2, 3]


def test_new_check_instance_finds_statistics_without_interval_times_fresh(
    dd_run_check, aggregator, clock, instance, global_tags
):
    # Submitting a snapshot without interval times changes no remembered source, but the statistics are still new.
    resources_only = {**instance, 'message_flows': False}
    check = IbmAceCheck('ibm_ace', {}, [resources_only])

    clock.queue.append(resource_payload('14:00:20', 8, 3, 10, 100))
    dd_run_check(check)
    clock.now += 50
    clock.queue.append(resource_payload('', 5, 4, 12, 101))
    dd_run_check(check)
    aggregator.reset()
    dd_run_check(IbmAceCheck('ibm_ace', {}, [resources_only]))

    tags = ['subscription:resource_statistics', *global_tags]
    aggregator.assert_service_check('ibm_ace.mq.subscription', ServiceCheck.OK, tags=tags, count=1)
