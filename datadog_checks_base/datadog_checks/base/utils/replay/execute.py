# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
import subprocess
import sys
import threading
from contextlib import contextmanager, nullcontext

from datadog_checks.base.utils.common import ensure_bytes, to_native_string
from datadog_checks.base.utils.format import json
from datadog_checks.base.utils.platform import Platform

from .constants import KNOWN_DATADOG_AGENT_SETTER_METHODS, EnvVars


@contextmanager
def _timer(timeout, callback):
    timer = threading.Timer(timeout, callback)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def run_with_isolation(check, aggregator, datadog_agent) -> tuple[str, bool]:
    """Return the isolated check's error report and whether the child confirmed successful completion.

    An empty error report alone does not establish success: timeouts are reported as warnings.
    """
    message_indicator = os.urandom(8).hex()
    instance = dict(check.instance)
    init_config = dict(check.init_config)

    # Prevent fork bomb
    instance.pop('process_isolation', None)
    init_config.pop('process_isolation', None)

    timeout = instance.pop('process_isolation_timeout', init_config.pop('process_isolation_timeout', None))
    if timeout is not None:
        timeout = float(timeout)

    env_vars = dict(os.environ)
    env_vars[EnvVars.MESSAGE_INDICATOR] = message_indicator
    env_vars[EnvVars.CHECK_NAME] = check.name
    env_vars[EnvVars.CHECK_ID] = check.check_id
    env_vars[EnvVars.INIT_CONFIG] = to_native_string(json.encode(init_config))
    env_vars[EnvVars.INSTANCE] = to_native_string(json.encode(instance))

    if Platform.is_windows():
        env_vars[EnvVars.DDTRACE] = "false"

    check_module = check.__module__
    check_class = check.__class__.__name__
    process = subprocess.Popen(
        [
            sys.executable,
            '-u',
            '-c',
            'from {check_module} import {check_class};'
            'from datadog_checks.base.utils.replay.redirect import run_check;'
            'run_check({check_class})'.format(check_module=check_module, check_class=check_class),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env_vars,
    )
    timed_out = False
    completed = False
    error_report = ''

    def _kill_on_timeout():
        nonlocal timed_out
        timed_out = True
        # currently this only kills the parent process; does not support checks that spawn sub-processes
        process.kill()

    timer = _timer(timeout, _kill_on_timeout) if timeout is not None else nullcontext()

    with process:
        check.log.info('Running check in a separate process')
        with timer:
            # To avoid blocking never use a pipe's file descriptor iterator. See https://bugs.python.org/issue3907
            for line in iter(process.stdout.readline, b''):
                line = line.rstrip().decode('utf-8')
                indicator, _, procedure = line.partition(':')
                if indicator != message_indicator:
                    check.log.debug(line)
                    continue

                check.log.trace(line)

                message_type, _, message = procedure.partition(':')
                message = json.decode(message)
                if message_type == 'aggregator':
                    getattr(aggregator, message['method'])(check, *message['args'], **message['kwargs'])
                elif message_type == 'log':
                    args = message.get('args', [])
                    if args:
                        getattr(check.log, message['method'])(args[0])
                elif message_type == 'datadog_agent':
                    method = message['method']
                    args = message['args']
                    if method == 'set_external_tags':
                        args = [[tuple(item) for item in args[0]]]
                    value = getattr(datadog_agent, method)(*args, **message['kwargs'])
                    if method not in KNOWN_DATADOG_AGENT_SETTER_METHODS:
                        try:
                            process.stdin.write(b'%s\n' % ensure_bytes(json.encode({'value': value})))
                            process.stdin.flush()
                        except BrokenPipeError:
                            break
                elif message_type == 'netrc_used':
                    check.netrc_usage.record()
                elif message_type == 'check_completed':
                    completed = True
                elif message_type == 'error':
                    check.log.error(message[0]['traceback'])
                    error_report = json.encode(message)
                    break
                else:
                    check.log.error(
                        'Unknown message type encountered during communication with the isolated process: %s',
                        message_type,
                    )
                    break
    if timed_out:
        check.log.error('Check timed out after %s seconds', timeout)
        check.warning('Check timed out and possibly reported incomplete data.')

    return error_report, completed and not timed_out and process.returncode == 0 and not error_report
