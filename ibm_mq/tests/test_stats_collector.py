# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pymqi
import pytest
from pymqi import CMQC, CMQCFC

from datadog_checks.base.log import TRACE_LEVEL, CheckLoggingAdapter
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.ibm_mq import IbmMqCheck
from datadog_checks.ibm_mq.collectors import stats_collector


@pytest.mark.unit
@pytest.mark.parametrize('convert_endianness', [False, True])
def test_collect_consecutive_statistics_messages(
    aggregator: AggregatorStub,
    get_check: Callable[[dict[str, Any]], IbmMqCheck],
    instance: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    convert_endianness: bool,
):
    if convert_endianness:
        instance['convert_endianness'] = True
    check = get_check(instance)
    start = datetime.now(timezone.utc) + timedelta(seconds=1)
    header = pymqi.CFH(Type=CMQCFC.MQCFT_STATISTICS, Command=CMQCFC.MQCMD_STATISTICS_Q, ParameterCount=3)
    date = pymqi.CFST(Parameter=CMQCFC.MQCAMO_START_DATE, String=start.strftime('%Y-%m-%d').encode())
    time = pymqi.CFST(Parameter=CMQCFC.MQCAMO_START_TIME, String=start.strftime('%H.%M.%S').encode())
    group = pymqi.CFGR(Parameter=CMQCFC.MQGACF_Q_STATISTICS_DATA, ParameterCount=4)
    queue_name = pymqi.CFST(Parameter=CMQC.MQCA_Q_NAME, String=b'TEST.QUEUE')
    queue_type = pymqi.CFIN(Parameter=CMQC.MQIA_Q_TYPE, Value=CMQC.MQQT_LOCAL)
    definition_type = pymqi.CFIN(Parameter=CMQC.MQIA_DEFINITION_TYPE, Value=CMQC.MQQDT_PREDEFINED)
    prefix = b''.join(part.pack() for part in (header, date, time, group, queue_name, queue_type, definition_type))
    messages = iter(prefix + pymqi.CFIN(Parameter=CMQCFC.MQIAMO_Q_MAX_DEPTH, Value=value).pack() for value in (3, 5))

    def get(max_length: int | None = None, md: pymqi.MD | None = None, gmo: pymqi.GMO | None = None) -> bytes:
        if convert_endianness:
            assert md is not None and gmo is not None
            assert md.Encoding == CMQC.MQENC_NATIVE
            assert md.CodedCharSetId == 1208
            assert gmo.Options & CMQC.MQGMO_CONVERT
            assert not gmo.Options & CMQC.MQGMO_WAIT
            assert md.MsgId in (b'', CMQC.MQMI_NONE)
            assert md.CorrelId in (b'', CMQC.MQCI_NONE)
            # MQGET writes the retrieved message's IDs back into the descriptor.
            md.MsgId = b'M' * 24
            md.CorrelId = b'C' * 24
        else:
            assert md is None and gmo is None

        message = next(messages, None)
        if message is None:
            raise pymqi.MQMIError(CMQC.MQCC_FAILED, CMQC.MQRC_NO_MSG_AVAILABLE)
        return message

    monkeypatch.setattr(stats_collector, 'Queue', Mock(return_value=Mock(get=get)))
    check.stats_collector.collect(Mock(), None)

    for value in (3, 5):
        aggregator.assert_metric('ibm_mq.stats.queue.q_max_depth', value=value, count=1)


@pytest.mark.unit
def test_trace_logs_statistics_metadata_only(
    get_check: Callable[[dict[str, Any]], IbmMqCheck],
    instance: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    instance['convert_endianness'] = True
    check = get_check(instance)
    message = (Path(__file__).with_name('fixtures') / 'statistics_queue.data').read_bytes()
    get = Mock(side_effect=[message, pymqi.MQMIError(CMQC.MQCC_FAILED, CMQC.MQRC_NO_MSG_AVAILABLE)])
    monkeypatch.setattr(stats_collector, 'Queue', Mock(return_value=Mock(get=get)))
    logger = logging.getLogger(__name__)
    check.stats_collector.log = CheckLoggingAdapter(logger)

    with caplog.at_level(TRACE_LEVEL, logger=logger.name):
        check.stats_collector.collect(Mock(), None)

    assert [record.getMessage() for record in caplog.records if record.levelno == TRACE_LEVEL] == [
        f'Stats message size: {len(message)} bytes',
        f'Stats PCF command: {CMQCFC.MQCMD_STATISTICS_Q}',
    ]
