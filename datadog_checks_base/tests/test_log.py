# -*- coding: utf-8 -*-

# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import logging
import warnings

import mock
import pytest
from ddtrace import tracer

from datadog_checks import log
from datadog_checks.base import AgentCheck
from datadog_checks.base.log import (
    DEFAULT_FALLBACK_LOGGER,
    AgentLogHandler,
    CheckLogFormatter,
    get_check_logger,
    init_logging,
)


def test_get_py_loglevel():
    # default value for invalid input
    assert log._get_py_loglevel(None) == logging.INFO
    # default value for valid unicode input encoding into an invalid key
    assert log._get_py_loglevel('dèbùg') == logging.INFO
    # check unicode works
    assert log._get_py_loglevel('crit') == logging.CRITICAL
    # check string works
    assert log._get_py_loglevel('crit') == logging.CRITICAL


def test_logging_capture_warnings():
    with mock.patch('logging.Logger.warning') as log_warning:
        warnings.warn("hello-world")  # noqa: B028

        log_warning.assert_not_called()  # warnings are NOT yet captured

        init_logging()  # from here warnings are captured as logs

        warnings.warn("hello-world")  # noqa: B028
        assert log_warning.call_count == 1
        warning_arg_index = 0
        msg = log_warning.mock_calls[0].args[warning_arg_index]
        assert "hello-world" in msg


def test_get_check_logger(caplog):
    class FooConfig(object):
        def __init__(self):
            self.log = get_check_logger()

        def do_something(self):
            self.log.warning("This is a warning")

    class MyCheck(AgentCheck):
        def __init__(self, *args, **kwargs):
            super(MyCheck, self).__init__(*args, **kwargs)
            self._config = FooConfig()

        def check(self, _):
            self._config.do_something()

    check = MyCheck()
    check.check({})

    assert check.log is check._config.log
    assert "This is a warning" in caplog.text


def test_get_check_logger_fallback(caplog):
    log = get_check_logger()

    log.warning("This is a warning")

    assert log is DEFAULT_FALLBACK_LOGGER
    assert "This is a warning" in caplog.text


def test_get_check_logger_argument_fallback(caplog):
    logger = logging.getLogger()
    log = get_check_logger(default_logger=logger)

    log.warning("This is a warning")

    assert log is logger
    assert "This is a warning" in caplog.text


@pytest.mark.parametrize(
    'logger_name,forwarded',
    [
        ('httpcore2', False),
        ('httpcore2.http11', False),
        ('httpx2', False),
        ('httpx2_example', True),
    ],
)
def test_agent_log_handler_filters_native_http_loggers(logger_name: str, forwarded: bool):
    message = 'synthetic HTTP diagnostic'
    record = logging.LogRecord(logger_name, logging.DEBUG, __file__, 1, message, (), None)
    with mock.patch('datadog_checks.base.log.datadog_agent.log') as agent_log:
        AgentLogHandler().handle(record)
    if forwarded:
        agent_log.assert_called_once()
        formatted, level = agent_log.call_args.args
        assert formatted.endswith(message)
        assert level == logging.DEBUG
    else:
        agent_log.assert_not_called()


class MockAgentLogHandler(logging.Handler):
    def __init__(self):
        super(MockAgentLogHandler, self).__init__()
        self.formatter = CheckLogFormatter()
        self.records = []

    def emit(self, record):
        self.records.append(self.format(record))


def test_check_id_is_stamped_on_records_once_the_agent_assigns_it(caplog):
    """The Agent assigns `check_id` after constructing the check, so records logged before that
    carry `unknown` and every record after it carries the real id."""
    caplog.set_level(logging.INFO)
    check = AgentCheck('test_check_id_stamping', {}, [{}])

    check.log.info("before the id is assigned")
    check.check_id = 'test:abc123'
    check.log.info("after the id is assigned")

    stamped = [record._check_id for record in caplog.records if 'the id is assigned' in record.getMessage()]
    assert stamped == ['unknown', 'test:abc123']


def test_check_id_can_be_assigned_when_a_subclass_replaces_the_logger():
    """`PrometheusScraperMixin` swaps `self.log` for a plain logger once `AgentCheck.__init__` has
    run, so assigning the id must not depend on `self.log` still being the adapter."""
    from datadog_checks.base.checks.prometheus import PrometheusCheck

    check = PrometheusCheck('test_replaced_logger', {}, {}, [{}])

    check.check_id = 'test:abc123'

    assert check.check_id == 'test:abc123'


@pytest.mark.parametrize('integration_tracing_enabled', [False, True])
def test_log_trace_context_injection(integration_tracing_enabled):
    def _tracing_enabled():
        return integration_tracing_enabled, False

    with mock.patch('datadog_checks.base.log.tracing_enabled', side_effect=_tracing_enabled):
        logger = logging.getLogger("test_log_trace_context_injection")
        logger.handlers = []
        handler = MockAgentLogHandler()
        assert handler.formatter.integration_tracing_enabled == integration_tracing_enabled

        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

        if integration_tracing_enabled:
            # ddtrace.auto patches the standard logging library to inject trace context.
            # We import it here directly to ensure this test is self-contained and does not
            # depend on test execution order or global state.
            # This is also the behavior found on the AgentCheck when decorated with @traced_class
            import ddtrace.auto  # noqa: F401

            with tracer.trace("test") as span:
                logger.info("hello")
                assert len(handler.records) == 1
                record = handler.records[0]
                trace_id_hex = format(span.trace_id, 'x')
                assert f"dd.trace_id={trace_id_hex} dd.span_id={span.span_id}" in record
        else:
            logger.info("hello", extra={'dd.trace_id': 1, 'dd.span_id': 2})
            assert len(handler.records) == 1
            record = handler.records[0]
            assert "dd.trace_id=1 dd.span_id=2" not in record
