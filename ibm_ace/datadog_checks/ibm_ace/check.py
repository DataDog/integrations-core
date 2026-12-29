# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import threading

import pymqi

from datadog_checks.base import AgentCheck

from .config_models import ConfigMixin
from .subscription import FlowMonitoringSubscription, ResourceStatisticsSubscription, is_fatal_connection_error


class IbmAceCheck(AgentCheck, ConfigMixin):
    __NAMESPACE__ = 'ibm_ace'

    def __init__(self, name, init_config, instances):
        super(IbmAceCheck, self).__init__(name, init_config, instances)

        self._tags = None
        self._connection_options = None
        self._queue_manager = None
        self._subscriptions = None
        # Guards `_running` and `_cancelled`, so that a run and `cancel` agree on which of them disconnects.
        self._state_lock = threading.Lock()
        self._running = False
        self._cancelled = False

        self.check_initializations.append(self.initialize_config)
        self.check_initializations.append(self.set_up_subscriptions)

    def check(self, _):
        with self._state_lock:
            if self._cancelled:
                # `cancel` may be closing the connection.
                return
            self._running = True

        try:
            for subscription in self._subscriptions:
                subscription.collect()
        except pymqi.MQMIError as e:
            if is_fatal_connection_error(e):
                # The failing subscription reported it already. The others share the unusable connection, including
                # those that read successfully earlier in this run.
                for other in self._subscriptions:
                    if other is not subscription:
                        other.report_connection_error(e)

                # Drop the dead handle so that the next run reconnects instead of failing on it forever.
                self.log.warning('MQ connection no longer usable (%s); will reconnect on the next run.', e)
                self.disconnect(reset_pacing=True)
            raise
        finally:
            self._end_run()

    def _end_run(self) -> None:
        # The run disconnects before it stops counting as running, so that `cancel` never makes MQ calls on the
        # connection at the same time as the run.
        with self._state_lock:
            cancelled = self._cancelled
        disconnect = not self.config.persist_connections or cancelled
        if disconnect:
            self.disconnect()

        with self._state_lock:
            self._running = False
            # `cancel` was called after the check above and left the disconnection to this run.
            disconnect = not disconnect and self._cancelled
        if disconnect:
            self.disconnect()

    def initialize_config(self):
        tags = [f'mq_server:{self.config.mq_server}', f'mq_port:{self.config.mq_port}']

        if self.config.tags:
            tags.extend(self.config.tags)

        self._tags = tuple(tags)

        cd = pymqi.CD()
        cd.ChannelName = self.config.channel.encode('utf-8')
        cd.ConnectionName = f'{self.config.mq_server}({self.config.mq_port})'.encode('utf-8')
        cd.ChannelType = pymqi.CMQC.MQCHT_CLNTCONN
        cd.TransportType = pymqi.CMQC.MQXPT_TCP
        cd.Version = getattr(pymqi.CMQC, f'MQCD_VERSION_{self.config.mqcd_version}')

        self._connection_options = {
            'cd': cd,
            'user': self.config.mq_user,
            'password': self.config.mq_password,
            # Without this, MQ binds the handle to the OS thread that connected. The Agent may run each check run on a
            # different thread, where a persisted handle fails with MQRC_HCONN_ERROR (2018).
            'opts': pymqi.CMQC.MQCNO_HANDLE_SHARE_BLOCK,
        }

        if self.config.tls_auth:
            cd.SSLCipherSpec = self.config.tls_cipher_spec.encode('utf-8')

            sco = pymqi.SCO()
            sco.KeyRepository = self.config.tls_key_repository_location.encode('utf-8')
            if self.config.tls_certificate_label:
                sco.CertificateLabel = self.config.tls_certificate_label.encode('utf-8')

            self._connection_options['sco'] = sco

    def set_up_subscriptions(self):
        subscriptions = []

        if self.config.resource_statistics:
            subscriptions.append(ResourceStatisticsSubscription(self, self._tags))

        if self.config.message_flows:
            subscriptions.append(FlowMonitoringSubscription(self, self._tags))

        self._subscriptions = subscriptions

    @property
    def queue_manager(self):
        if self._queue_manager is None:
            queue_manager = pymqi.QueueManager(None)
            cd = self._connection_options['cd']
            self.log.info(
                'Connecting to MQ: connection=%s | queue manager=%s | channel=%s | user=%s',
                cd.ConnectionName.decode('utf-8'),
                self.config.queue_manager,
                self.config.channel,
                self.config.mq_user,
            )
            queue_manager.connect_with_options(self.config.queue_manager, **self._connection_options)
            self._queue_manager = queue_manager

        return self._queue_manager

    def disconnect(self, reset_pacing: bool = False) -> None:
        for subscription in self._subscriptions or ():
            subscription.disconnect(reset_pacing=reset_pacing)

        # Never keep a connection cached that failed to close: it may be the dead handle being discarded.
        queue_manager, self._queue_manager = self._queue_manager, None
        if queue_manager is not None:
            self.log.debug('Closing queue manager connection.')
            try:
                queue_manager.disconnect()
            except Exception as e:
                self.log.debug('Ignoring error closing queue manager connection: %s', e)

    def cancel(self):
        # Called from another thread, possibly during a run, and must not block. The shared connection handle makes
        # MQ calls wait for a read in progress on another thread, so a run in progress disconnects when it ends.
        with self._state_lock:
            self._cancelled = True
            running = self._running

        if not running:
            self.disconnect()
