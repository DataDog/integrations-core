# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import hashlib
import time
import traceback
from abc import ABC, abstractmethod
from time import monotonic

import pymqi

from datadog_checks.base.constants import ServiceCheck
from datadog_checks.base.utils.serialization import from_json, json, sort_keys_kwargs, to_json
from datadog_checks.base.utils.time import get_timestamp

from .flows import MessageFlowStatistics, get_statistics
from .resources import get_resource

try:
    import datadog_agent
except ImportError:
    from datadog_checks.base.stubs import datadog_agent

# https://www.ibm.com/docs/en/app-connect/12.0?topic=performance-resource-statistics
# https://www.ibm.com/docs/en/app-connect/12.0?topic=data-message-flow-accounting-statistics-collection-options
SNAPSHOT_UPDATE_INTERVAL = 20

# `pymqi.SD()` defaults to SubLevel 0, which receives no retained publications and nothing at all while a subscriber
# at a higher SubLevel matches the topic.
# https://www.ibm.com/docs/en/ibm-mq/9.4?topic=mqsd-sublevel-mqlong
SUBSCRIPTION_LEVEL = 1

# How long a run keeps reading already queued messages once its time budget is spent.
MAX_DRAIN_SECONDS = 5

# How long a subscription opened by a run waits for publications when the time budget is already spent.
NEW_SUBSCRIPTION_GRACE_SECONDS = 2

# How long a subscription can go without a new snapshot before it is reported as stale.
STALE_SNAPSHOT_SECONDS = 3 * SNAPSHOT_UPDATE_INTERVAL

# How long a source that is no longer received is remembered for de-duplication.
SUBMITTED_SNAPSHOT_TTL_SECONDS = 24 * 60 * 60

# How often the de-duplication cache is rewritten when only the receive times changed.
SUBMITTED_SNAPSHOT_REFRESH_SECONDS = 60 * 60

# Resource counts documented as per statistics interval; the others are totals, so the newest value is kept.
# https://www.ibm.com/docs/en/app-connect/12.0?topic=data-jdbc-connection-pools
INTERVAL_RESOURCE_COUNTS = {
    'JDBCConnectionPools': ('CumulativeRequests',),
}

# Reason codes after which the connection handle is unusable.
FATAL_CONNECTION_REASONS = frozenset(
    reason
    for reason in (
        getattr(pymqi.CMQC, name, None)
        for name in (
            'MQRC_CONNECTION_BROKEN',  # 2009
            'MQRC_HCONN_ERROR',  # 2018
            'MQRC_HOBJ_ERROR',  # 2019
            'MQRC_Q_MGR_NOT_AVAILABLE',  # 2059
            'MQRC_Q_MGR_QUIESCING',  # 2161
            'MQRC_Q_MGR_STOPPING',  # 2162
            'MQRC_CONNECTION_QUIESCING',  # 2202
            'MQRC_CONNECTION_STOPPING',  # 2203
        )
    )
    if reason is not None
)


def is_fatal_connection_error(error: BaseException) -> bool:
    return isinstance(error, pymqi.MQMIError) and error.reason in FATAL_CONNECTION_REASONS


def get_unique_name(check_id: str, topic_string: str) -> str:
    # https://www.ibm.com/docs/en/ibm-mq/9.2?topic=reference-crtmqmsub-create-mq-subscription#q084220___q084220SUBNAME
    hostname = datadog_agent.get_hostname()
    data = topic_string.encode('utf-8')
    return f'datadog-{check_id}-{hostname}-{hashlib.sha256(data).hexdigest()}'


def _to_number(value: object) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _add_counts(earlier: float | str | None, newest: float | str | None) -> float | str | None:
    # Like `AgentCheck.count`, accept numbers given as strings.
    try:
        return float(earlier or 0) + float(newest or 0)
    except (TypeError, ValueError):
        return newest


def _get_identity(data: dict, keys: tuple[str, ...]) -> tuple[str, ...] | None:
    values = tuple(data.get(key) for key in keys)
    if not all(isinstance(value, str) and value for value in values):
        return None

    return values


COMBINE_ERRORS = (AttributeError, KeyError, TypeError, ValueError)


def _get_resource_key(resource_name: str, identifier: dict, index: int) -> tuple:
    # Pools of different JDBC providers can share a name; rows with neither fall back to their position.
    provider = identifier.get('NameOfJDBCProvider')
    return resource_name, identifier.get('name', None if provider else index), provider


class Subscription(ABC):
    TYPE: str
    TOPIC_STRING: str
    # Whether MQ keeps the last publication of each topic and sends it to every new subscription.
    RETAINED: bool = False

    def __init__(self, check, tags):
        self.check = check
        self.tags = tags
        self.name = get_unique_name(check.check_id, self.TOPIC_STRING)

        self._options = pymqi.GMO(
            Options=pymqi.CMQC.MQGMO_NO_SYNCPOINT
            + pymqi.CMQC.MQGMO_FAIL_IF_QUIESCING
            + pymqi.CMQC.MQGMO_WAIT
            # Remove an oversized message instead of leaving it at the head of the queue.
            + pymqi.CMQC.MQGMO_ACCEPT_TRUNCATED_MSG
        )

        self._last_execution_time = None
        self._sub = None
        # Message ID -> identity of the last snapshot submitted, persisted so that retained copies are not resubmitted.
        self._submitted = None
        self._last_seen = {}
        self._received_sources = False
        self._submitted_changed = False
        self._last_saved = None
        self._returned = {}
        self._last_new_snapshot_time = None
        self._connection_error = None

    def collect(self) -> None:
        """
        Read and submit the snapshots published since the previous run.

        Errors are raised only after everything already read is submitted, since read messages cannot be read again.
        """
        messages = self.get_latest_messages()
        error, self._connection_error = self._connection_error, None
        submission_error = None
        try:
            for message_id, message in messages:
                try:
                    self.submit_message(message)
                    self._last_new_snapshot_time = get_timestamp()
                except Exception as e:
                    self.check.log.error(
                        'Failed to submit statistics on subscription %s for %s: %s', self.TYPE, message_id, e
                    )
                    submission_error = submission_error or e

                # Even on failure, so that a retained copy does not fail again on every run.
                self._mark_submitted(message_id)

            if self._received_sources:
                self._save_submitted()
        finally:
            if error is not None:
                raise error

        if submission_error is not None:
            raise submission_error

    @abstractmethod
    def submit_message(self, message: dict) -> None:
        """Submit the metrics of one source, as `combine` returned them."""

    def combine(self, previous: dict | None, message: dict) -> dict:
        """
        Combine a source's snapshot with what `combine` returned for its earlier snapshots of the same run, if any.

        By default the newest snapshot replaces the earlier ones.
        """
        return message

    @abstractmethod
    def get_message_id(self, message: dict) -> tuple:
        """Return what identifies the source of a message: the fields its metrics are tagged with."""

    @abstractmethod
    def get_snapshot_identity(self, message: dict) -> tuple[str, ...] | None:
        """
        Return an identity of the statistics interval a message covers, or `None` to never de-duplicate it.
        """

    def get_latest_messages(self) -> list[tuple[tuple, dict]]:
        """
        Return, for each source, its message ID and the combination of its snapshots not submitted before.

        A snapshot equal to the last one submitted is a retained copy and is skipped.
        """
        if self._last_execution_time is None:
            self._last_execution_time = get_timestamp()
        submitted = self._get_submitted()

        # A new subscription only receives what is published from now on, so it waits briefly even past the budget.
        new_subscription = self._sub is None
        grace_end = None

        tags = self._get_service_check_tags()
        message_cache = {}
        combined = set()
        self._returned = {}
        received_sources = set()
        # Use as an ordered set
        unknown_errors = {}
        truncated = False
        connection_error = None
        drain_start = None

        while True:
            # Once the time budget is spent, read only what is already queued, so that no backlog builds up.
            draining = drain_start is not None or self._get_elapsed_time() >= SNAPSHOT_UPDATE_INTERVAL

            try:
                sub = self.sub
                if new_subscription and grace_end is None:
                    grace_end = monotonic() + NEW_SUBSCRIPTION_GRACE_SECONDS
                if draining and drain_start is None:
                    drain_start = monotonic()

                wait_interval = None
                if draining:
                    wait_interval = max(0, int((grace_end - monotonic()) * 1000)) if grace_end is not None else 0

                payload = sub.get(self.check.config.max_message_length, pymqi.md(), self._get_options(wait_interval))
            except pymqi.MQMIError as e:
                if is_fatal_connection_error(e):
                    connection_error = e
                    break

                if e.reason in (pymqi.CMQC.MQRC_TRUNCATED_MSG_ACCEPTED, pymqi.CMQC.MQRC_TRUNCATED_MSG_FAILED):
                    self.check.log.warning(
                        'Message on subscription %s exceeded %d-byte buffer and was skipped. '
                        'Increase max_message_length in the integration configuration.',
                        self.TYPE,
                        self.check.config.max_message_length,
                    )
                    truncated = True
                    if e.reason == pymqi.CMQC.MQRC_TRUNCATED_MSG_FAILED:
                        # The message stays on the queue after a failed MQGET; continue would re-read it in a hot loop.
                        break
                elif e.comp == pymqi.CMQC.MQCC_FAILED and e.reason == pymqi.CMQC.MQRC_NO_MSG_AVAILABLE:
                    if draining:
                        break
                else:
                    unknown_errors[str(e)] = traceback.format_exc()
                    time.sleep(1)
                    if draining:
                        break
            else:
                try:
                    message = self.parse_message(payload)
                    message_id = self.get_message_id(message)
                    hash(message_id)
                    identity = self.get_snapshot_identity(message)
                except (KeyError, TypeError, ValueError) as e:
                    # Skipped, since a retained copy would otherwise fail every run.
                    self.check.log.warning(
                        'Failed to parse message on subscription %s: %s',
                        self.TYPE,
                        e,
                    )
                else:
                    received_sources.add(message_id)
                    if identity is None or (
                        identity != submitted.get(message_id) and (message_id, identity) not in combined
                    ):
                        combined.add((message_id, identity))
                        combined_message = self._combine(message_id, message_cache.get(message_id), message)
                        if combined_message is not None:
                            message_cache[message_id] = combined_message
                            self._returned[message_id] = identity

            if drain_start is not None and monotonic() - drain_start >= MAX_DRAIN_SECONDS:
                break

        if connection_error is not None:
            self.report_connection_error(connection_error)
        elif unknown_errors:
            status_message = 'Subscription error for topic string: {}'.format(self.TOPIC_STRING)
            self._submit_health_status(ServiceCheck.CRITICAL, tags, status_message)
            for error in unknown_errors.values():
                self.check.log.error('%s\n%s', status_message, error)
        elif truncated:
            status_message = (
                'Subscription for {} received a message exceeding the buffer size. '
                'Increase max_message_length in the integration configuration.'.format(self.TOPIC_STRING)
            )
            self._submit_health_status(ServiceCheck.WARNING, tags, status_message)
        elif not message_cache and self._snapshots_are_stale():
            if received_sources:
                status_message = (
                    'Subscription found no new statistics in the last {} seconds for topic string: {}'.format(
                        STALE_SNAPSHOT_SECONDS, self.TOPIC_STRING
                    )
                )
            else:
                status_message = 'Subscription found nothing for topic string: {}'.format(self.TOPIC_STRING)
            self._submit_health_status(ServiceCheck.WARNING, tags, status_message)
            self.check.log.warning(status_message)
        else:
            self._submit_health_status(ServiceCheck.OK, tags)

        messages = list(message_cache.items())
        self.check.gauge('messages.current', len(received_sources), tags=tags)
        self.check.log.trace('Messages found for subscription type `%s`: %s', self.TYPE, messages)

        self._last_execution_time = get_timestamp()
        # An idle source on an open subscription still has a retained copy that the next subscription will receive.
        still_retained = submitted if self.RETAINED and not new_subscription and connection_error is None else ()
        for message_id in [*still_retained, *received_sources]:
            self._last_seen[message_id] = self._last_execution_time
        self._received_sources = bool(received_sources)
        self._connection_error = connection_error
        return messages

    def _combine(self, message_id: tuple, previous: dict | None, message: dict) -> dict | None:
        """
        Return `combine(previous, message)`, the newest snapshot alone if only the earlier ones are malformed, or
        `None` to skip a malformed newest snapshot.
        """
        try:
            return self.combine(previous, message)
        except COMBINE_ERRORS as e:
            if self._can_combine(message):
                self.check.log.warning(
                    'Failed to combine earlier snapshots on subscription %s for %s, keeping the newest: %s',
                    self.TYPE,
                    message_id,
                    e,
                )
                return message

            self.check.log.warning(
                'Skipping a snapshot that cannot be combined on subscription %s for %s: %s', self.TYPE, message_id, e
            )
            return None

    def _can_combine(self, message: dict) -> bool:
        try:
            self.combine(message, message)
        except COMBINE_ERRORS:
            return False
        return True

    def _mark_submitted(self, message_id: tuple) -> None:
        """
        Record that what `get_latest_messages` returned for a message ID has been submitted.
        """
        identity = self._returned.pop(message_id, None)
        submitted = self._get_submitted()
        if identity is not None and submitted.get(message_id) != identity:
            submitted[message_id] = identity
            self._submitted_changed = True

    def report_connection_error(self, error: pymqi.MQMIError) -> None:
        """Report that the subscription cannot be read because the connection to MQ is unusable."""
        status_message = 'Subscription connection error for topic string: {}'.format(self.TOPIC_STRING)
        self._submit_health_status(ServiceCheck.CRITICAL, self._get_service_check_tags(), status_message)
        self.check.log.error('%s: %s', status_message, error)

    def parse_message(self, payload):
        return json.loads(payload.decode('utf-8'))

    @property
    def sub(self):
        if self._sub is None:
            sub = pymqi.Subscription(self.check.queue_manager)
            # https://dsuch.github.io/pymqi/examples.html#how-to-subscribe-to-topics-and-avoid-mqrc-sub-already-exists-at-the-same-time
            self.check.log.debug('Subscribing to `%s` topic string: %s.', self.TYPE, self.TOPIC_STRING)
            # An explicit descriptor is the only way to set SubLevel.
            sub_desc = pymqi.SD()
            sub_desc['Options'] = (
                pymqi.CMQC.MQSO_CREATE + pymqi.CMQC.MQSO_RESUME + pymqi.CMQC.MQSO_NON_DURABLE + pymqi.CMQC.MQSO_MANAGED
            )
            sub_desc['SubLevel'] = SUBSCRIPTION_LEVEL
            sub_desc.set_vs('SubName', self.name)
            sub_desc.set_vs('ObjectString', self.TOPIC_STRING)
            sub.sub(sub_desc=sub_desc)
            self._sub = sub

        return self._sub

    def disconnect(self, reset_pacing: bool = False) -> None:
        """
        Close the subscription. With `reset_pacing`, after a lost connection, the next run starts a full collection
        window.
        """
        if reset_pacing:
            self._last_execution_time = None

        sub, self._sub = self._sub, None
        if sub is not None:
            try:
                sub.close(sub_close_options=pymqi.CMQC.MQCO_REMOVE_SUB, close_sub_queue=True)
            except Exception as e:
                # The handle may already be unusable.
                self.check.log.debug('Ignoring error closing `%s` subscription: %s', self.TYPE, e)

    def _get_submitted(self) -> dict:
        if self._submitted is None:
            self._submitted = {}
            cached = self.check.read_persistent_cache(self._submitted_cache_key)
            try:
                state = from_json(cached) if cached else {}
                for message_id, identity, last_seen in state.get('submitted', ()):
                    self._submitted[tuple(message_id)] = tuple(identity)
                    self._last_seen.setdefault(tuple(message_id), float(last_seen))
                if self._last_new_snapshot_time is None:
                    self._last_new_snapshot_time = state.get('last_new_snapshot_time')
            except (AttributeError, TypeError, ValueError) as e:
                self.check.log.debug('Ignoring unreadable cache of snapshots submitted on %s: %s', self.TYPE, e)

        return self._submitted

    def _save_submitted(self) -> None:
        submitted = self._get_submitted()
        now = get_timestamp()
        oldest = now - SUBMITTED_SNAPSHOT_TTL_SECONDS
        for message_id in [message_id for message_id in submitted if self._last_seen.get(message_id, 0) < oldest]:
            del submitted[message_id]
            self._last_seen.pop(message_id, None)
            self._submitted_changed = True

        # Also saved after new statistics, so that a new check instance does not report them as stale.
        if (
            not self._submitted_changed
            and self._last_saved is not None
            and (self._last_new_snapshot_time is None or self._last_new_snapshot_time <= self._last_saved)
            and now - self._last_saved < SUBMITTED_SNAPSHOT_REFRESH_SECONDS
        ):
            return

        state = {
            'submitted': [
                [list(message_id), list(identity), self._last_seen.get(message_id)]
                for message_id, identity in submitted.items()
            ],
            'last_new_snapshot_time': self._last_new_snapshot_time,
        }
        self.check.write_persistent_cache(self._submitted_cache_key, to_json(state))
        self._submitted_changed = False
        self._last_saved = now

    @property
    def _submitted_cache_key(self) -> str:
        return f'{self.TYPE}.submitted_snapshots'

    def _snapshots_are_stale(self) -> bool:
        return (
            self._last_new_snapshot_time is None
            or get_timestamp() - self._last_new_snapshot_time >= STALE_SNAPSHOT_SECONDS
        )

    def _get_service_check_tags(self) -> list[str]:
        return [f'subscription:{self.TYPE}', *self.tags]

    def _submit_health_status(self, status, tags, message=None):
        self.check.service_check('mq.subscription', status, tags=tags, message=message)

    def _get_elapsed_time(self):
        return get_timestamp() - self._last_execution_time

    def _get_options(self, wait_interval: int | None = None) -> pymqi.GMO:
        """Return the options of a read that waits `wait_interval` ms, by default until the time budget is spent."""
        if wait_interval is None:
            wait_interval = int(max(2, SNAPSHOT_UPDATE_INTERVAL - self._get_elapsed_time()) * 1000)
        self._options['WaitInterval'] = wait_interval
        return self._options


class ResourceStatisticsSubscription(Subscription):
    TYPE = 'resource_statistics'
    TOPIC_STRING = '$SYS/Broker/+/Statistics/JSON/Resource/#'

    def get_message_id(self, message: dict) -> tuple:
        data = message['ResourceStatistics']
        return data['brokerLabel'], data['executionGroupName']

    def get_snapshot_identity(self, message: dict) -> tuple[str, ...] | None:
        return _get_identity(message['ResourceStatistics'], ('endDate', 'endTime', 'startDate', 'startTime'))

    def combine(self, previous: dict | None, message: dict) -> dict:
        """
        Take the newest snapshot, with the counts that cover a single interval summed over the snapshots.
        """
        if previous is None:
            return message

        earlier = {
            _get_resource_key(resource['name'], identifier, index): identifier
            for resource in previous['ResourceStatistics'].get('ResourceType', ())
            if resource.get('name') in INTERVAL_RESOURCE_COUNTS
            for index, identifier in enumerate(resource.get('resourceIdentifier', ()))
        }
        resource_types = []
        for resource in message['ResourceStatistics'].get('ResourceType', ()):
            interval_counts = INTERVAL_RESOURCE_COUNTS.get(resource.get('name'), ())
            if interval_counts:
                identifiers = []
                for index, identifier in enumerate(resource.get('resourceIdentifier', ())):
                    earlier_identifier = earlier.get(_get_resource_key(resource['name'], identifier, index), {})
                    identifier = dict(identifier)
                    for metric in interval_counts:
                        if metric in identifier:
                            identifier[metric] = _add_counts(earlier_identifier.get(metric), identifier[metric])
                    identifiers.append(identifier)
                resource = {**resource, 'resourceIdentifier': identifiers}
            resource_types.append(resource)

        return {**message, 'ResourceStatistics': {**message['ResourceStatistics'], 'ResourceType': resource_types}}

    def submit_message(self, message: dict) -> None:
        """
        https://www.ibm.com/docs/en/app-connect/12.0?topic=data-example-xml-publication-resource-statistics
        """
        resource_statistics = message['ResourceStatistics']
        resource_tags = [
            f'integration_node:{resource_statistics["brokerLabel"]}',
            f'integration_server:{resource_statistics["executionGroupName"]}',
            *self.tags,
        ]

        for resource_data in resource_statistics['ResourceType']:
            resource = get_resource(resource_data['name'])

            for metric_data in resource_data['resourceIdentifier']:
                tags = resource.parse_tags(resource_tags, metric_data)

                for metric, value in metric_data.items():
                    # ACE can emit a malformed entry with an empty key instead of `name`.
                    if not metric:
                        self.check.log.debug(
                            'Skipping resourceIdentifier entry with malformed key for resource %s: value=%r, tags=%s',
                            resource_data['name'],
                            value,
                            tags,
                        )
                        continue

                    resource.submit(self.check, metric, value, tags)


class FlowMonitoringSubscription(Subscription):
    TYPE = 'message_flows'
    TOPIC_STRING = '$SYS/Broker/+/Statistics/JSON/SnapShot/#/applications/#'
    RETAINED = True

    def parse_message(self, payload):
        # The payloads are malformed so we must remove everything before the JSON:
        # RFH \x02\x00\x00\x00\xe4\x00\x00\x00"\x02\x00\x00\xb8\x04\x00\x00MQSTR   \x00\x00\x00...
        return super().parse_message(payload[payload.index(b'{') :])

    def get_message_id(self, message: dict) -> tuple:
        data = message['WMQIStatisticsAccounting']['MessageFlow']
        # Every field the metrics are tagged with.
        return (
            data['BrokerLabel'],
            data['ExecutionGroupName'],
            data['MessageFlowName'],
            data.get('ApplicationName'),
            data.get('AccountingOrigin'),
        )

    def get_snapshot_identity(self, message: dict) -> tuple[str, ...] | None:
        # The topic is retained, so a snapshot without interval times is identified by its content.
        return _get_identity(
            message['WMQIStatisticsAccounting']['MessageFlow'], ('EndDate', 'EndTime', 'StartDate', 'StartTime')
        ) or (hashlib.sha256(to_json(message, **sort_keys_kwargs).encode('utf-8')).hexdigest(),)

    def combine(self, previous: dict | None, message: dict) -> dict:
        """
        Counts are summed over the snapshots, since each covers a different interval, and the `Maximum*` and `Minimum*`
        gauges cover all of them. Everything else is taken from the newest snapshot.
        """
        if previous is None:
            return message

        newest = message['WMQIStatisticsAccounting']
        flow = dict(newest['MessageFlow'])
        earlier = previous['WMQIStatisticsAccounting']['MessageFlow']
        # An interval without input messages has no meaningful minimum.
        earlier_active = (_to_number(earlier.get('TotalInputMessages')) or 0) > 0
        newest_active = (_to_number(flow.get('TotalInputMessages')) or 0) > 0
        for metric in MessageFlowStatistics.GAUGES:
            if metric not in flow or metric not in earlier:
                continue

            values = (_to_number(earlier[metric]), _to_number(flow[metric]))
            if None in values:
                continue
            if metric.startswith('Maximum'):
                flow[metric] = max(values)
            elif metric.startswith('Minimum') and earlier_active:
                flow[metric] = min(values) if newest_active else values[0]

        for metric in MessageFlowStatistics.COUNTS:
            if metric in flow:
                flow[metric] = _add_counts(
                    previous['WMQIStatisticsAccounting']['MessageFlow'].get(metric), flow[metric]
                )

        return {**message, 'WMQIStatisticsAccounting': {**newest, 'MessageFlow': flow}}

    def submit_message(self, message: dict) -> None:
        """
        https://www.ibm.com/docs/en/app-connect/12.0?topic=data-json-publication-message-flow-accounting-statistics
        """
        for name, data in message['WMQIStatisticsAccounting'].items():
            statistics = get_statistics(name)
            if statistics is None:
                self.check.log.debug(
                    'Not collecting flow statistic group: %s. Refer to the Datadog IBM ACE documentation for '
                    'list of collected metrics.',
                    name,
                )
                continue

            statistics.submit(self.check, data, self.tags)
