# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import ssl
import threading
import time
from unittest.mock import Mock, call, patch

import pymysql
import pytest

from datadog_checks.mysql import MySql
from datadog_checks.mysql.connections import (
    AWSTokenProvider,
    MySQLConnectionArgs,
    MySQLConnectionManager,
    TokenProvider,
)
from datadog_checks.mysql.version_utils import MySQLVersion

from . import common

pytestmark = pytest.mark.unit


class FakeTokenProvider(TokenProvider):
    def __init__(self, ttl_seconds, **kwargs):
        super().__init__(**kwargs)
        self.calls = 0
        self._ttl = ttl_seconds

    def _fetch_token(self):
        self.calls += 1
        return f"token{self.calls}", time.time() + self._ttl


def _make_conn(name='conn', *, open=True):
    conn = Mock(name=name)
    conn.open = open
    return conn


def _make_manager(connection_args=None, *, version=None, ping_interval=30.0, max_lifetime=3600.0):
    check = Mock()
    check.version = version
    args = connection_args or MySQLConnectionArgs(host='localhost', port=3306, user='u', password='p')
    return check, MySQLConnectionManager(check, args, ping_interval=ping_interval, max_lifetime=max_lifetime)


# ---------------------------------------------------------------------------
# TokenProvider
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'ttl_seconds, skew_seconds, expected_second_token, expected_calls',
    [
        pytest.param(1000, 60, "token1", 1, id='cached_within_ttl'),
        pytest.param(30, 60, "token2", 2, id='refreshed_within_skew_window'),
        pytest.param(0, 0, "token2", 2, id='refreshed_after_expiry'),
    ],
)
def test_token_provider_caching(ttl_seconds, skew_seconds, expected_second_token, expected_calls):
    provider = FakeTokenProvider(ttl_seconds=ttl_seconds, skew_seconds=skew_seconds)

    assert provider.get_token() == "token1"
    assert provider.get_token() == expected_second_token
    assert provider.calls == expected_calls


@patch('datadog_checks.mysql.aws.generate_rds_iam_token')
def test_aws_token_provider_fetches_iam_token(mock_generate_token):
    mock_generate_token.return_value = "iam_token_123"
    provider = AWSTokenProvider(
        host='mydb.us-east-1.rds.amazonaws.com',
        port=3306,
        username='datadog',
        region='us-east-1',
        role_arn='arn:aws:iam::123456789012:role/DatadogRole',
    )

    assert provider.get_token() == "iam_token_123"
    mock_generate_token.assert_called_once_with(
        host='mydb.us-east-1.rds.amazonaws.com',
        port=3306,
        username='datadog',
        region='us-east-1',
        role_arn='arn:aws:iam::123456789012:role/DatadogRole',
    )


# ---------------------------------------------------------------------------
# MySQLConnectionArgs
# ---------------------------------------------------------------------------


def test_connection_args_regular_password():
    kwargs = MySQLConnectionArgs(host='h', port=3306, user='u', password='p').as_kwargs()

    assert kwargs['user'] == 'u'
    assert kwargs['password'] == 'p'
    assert kwargs['host'] == 'h'
    assert kwargs['port'] == 3306
    assert kwargs['autocommit'] is True


def test_connection_args_uses_token_provider_for_password():
    provider = Mock()
    provider.get_token.return_value = 'fresh_token'
    kwargs = MySQLConnectionArgs(host='h', user='u', password='static', token_provider=provider).as_kwargs()

    assert kwargs['password'] == 'fresh_token'
    provider.get_token.assert_called_once()


def test_connection_args_unix_socket_overrides_host():
    kwargs = MySQLConnectionArgs(host='h', unix_socket='/tmp/mysql.sock', user='u', password='p').as_kwargs()

    assert kwargs['unix_socket'] == '/tmp/mysql.sock'
    assert 'host' not in kwargs


def test_connection_args_defaults_file_short_circuits():
    kwargs = MySQLConnectionArgs(defaults_file='/etc/my.cnf', host='h', user='u', password='p').as_kwargs()

    assert kwargs['read_default_file'] == '/etc/my.cnf'
    assert 'user' not in kwargs
    assert 'password' not in kwargs
    assert 'host' not in kwargs


# ---------------------------------------------------------------------------
# MySQLConnectionManager
# ---------------------------------------------------------------------------


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_open_connection_closes_on_exit_and_error(mock_connect):
    first, second = _make_conn('first'), _make_conn('second')
    mock_connect.side_effect = [first, second]
    _, manager = _make_manager()

    with manager.open_connection() as conn:
        assert conn is first
    first.close.assert_called_once()

    with pytest.raises(RuntimeError, match='boom'):
        with manager.open_connection() as conn:
            assert conn is second
            raise RuntimeError('boom')
    second.close.assert_called_once()


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_reuses_live_connection_and_throttles_ping(mock_connect):
    conn = _make_conn('conn')
    mock_connect.return_value = conn
    _, manager = _make_manager(ping_interval=30.0)

    with patch(
        'datadog_checks.mysql.connections.time.monotonic', side_effect=[100.0, 100.0, 105.0, 105.0, 140.0, 140.0]
    ):
        with manager.get_connection('statement-samples') as first:
            pass
        # Within ping_interval: reused without calling ping()
        with manager.get_connection('statement-samples') as second:
            pass
        # Past ping_interval: pinged once and still reused
        with manager.get_connection('statement-samples') as third:
            pass

    assert first is second is third is conn
    assert mock_connect.call_count == 1
    conn.ping.assert_called_once_with(reconnect=False)


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_rotates_connection_after_max_lifetime(mock_connect):
    provider = FakeTokenProvider(ttl_seconds=0, skew_seconds=0)
    args = MySQLConnectionArgs(host='h', port=3306, user='u', password='static', token_provider=provider)
    first, second = _make_conn('first'), _make_conn('second')
    mock_connect.side_effect = [first, second]
    _, manager = _make_manager(args, ping_interval=30.0, max_lifetime=60.0)

    # Actively polled every 25s (< ping_interval=30s), so ping is never called, yet at t=165
    # (age 65s >= max_lifetime=60s) the connection rotates and fetches a fresh token.
    with patch(
        'datadog_checks.mysql.connections.time.monotonic',
        side_effect=[100.0, 100.0, 125.0, 125.0, 150.0, 150.0, 165.0, 165.0, 165.0, 175.0, 175.0],
    ):
        with manager.get_connection('statement-metrics') as c1:
            assert c1 is first
        with manager.get_connection('statement-metrics') as c2:
            assert c2 is first
        with manager.get_connection('statement-metrics') as c3:
            assert c3 is first
        with manager.get_connection('statement-metrics') as c4:
            assert c4 is second
        with manager.get_connection('statement-metrics') as c5:
            assert c5 is second

    first.ping.assert_not_called()
    first.close.assert_called_once()
    second.close.assert_not_called()
    assert mock_connect.call_count == 2
    assert mock_connect.call_args_list[0].kwargs['password'] == 'token1'
    assert mock_connect.call_args_list[1].kwargs['password'] == 'token2'


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_recreates_dead_connection(mock_connect):
    dead, alive = _make_conn('dead'), _make_conn('alive')
    dead.ping.side_effect = Exception("connection lost")
    mock_connect.side_effect = [dead, alive]
    _, manager = _make_manager(ping_interval=0.0)

    with manager.get_connection('database-metadata') as first:
        assert first is dead
    with manager.get_connection('database-metadata') as second:
        assert second is alive

    assert mock_connect.call_count == 2
    dead.close.assert_called_once()


@pytest.mark.parametrize(
    'error, mark_closed',
    [
        pytest.param(pymysql.err.OperationalError(2006, 'MySQL server has gone away'), False, id='server_gone_away'),
        pytest.param(pymysql.err.OperationalError(2013, 'Lost connection'), False, id='lost_connection'),
        pytest.param(pymysql.err.OperationalError(2014, 'Commands out of sync'), False, id='out_of_sync'),
        pytest.param(pymysql.err.InterfaceError(0, ''), False, id='interface_error'),
        pytest.param(OSError('Broken pipe'), False, id='os_error'),
        pytest.param(pymysql.err.DatabaseError(1000, 'Closed mid-query'), True, id='closed_connection'),
    ],
)
@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_evicts_connection_on_connection_error(mock_connect, error, mark_closed):
    broken, fresh = _make_conn('broken'), _make_conn('fresh')
    mock_connect.side_effect = [broken, fresh]
    _, manager = _make_manager()

    with pytest.raises(type(error)):
        with manager.get_connection('statement-metrics') as conn:
            if mark_closed:
                conn.open = False
            raise error

    broken.close.assert_called_once()
    assert not manager.has_connection('statement-metrics')

    with manager.get_connection('statement-metrics') as conn:
        assert conn is fresh


@pytest.mark.parametrize(
    'error',
    [
        pytest.param(pymysql.err.ProgrammingError(1146, "Table doesn't exist"), id='programming_error'),
        pytest.param(pymysql.err.OperationalError(1305, "PROCEDURE does not exist"), id='missing_procedure'),
        pytest.param(pymysql.err.OperationalError(1142, "SELECT command denied"), id='table_access_denied'),
        pytest.param(pymysql.err.OperationalError(1205, "Lock wait timeout exceeded"), id='lock_wait_timeout'),
        pytest.param(pymysql.err.OperationalError(3024, "Query execution interrupted"), id='max_execution_time'),
    ],
)
@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_keeps_connection_on_non_connection_sql_error(mock_connect, error):
    conn = _make_conn('conn')
    mock_connect.return_value = conn
    _, manager = _make_manager()

    with pytest.raises(type(error)):
        with manager.get_connection('statement-samples'):
            raise error

    conn.close.assert_not_called()
    assert manager.has_connection('statement-samples')


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_keeps_separate_connection_per_key(mock_connect):
    mock_connect.side_effect = [_make_conn('a'), _make_conn('b')]
    _, manager = _make_manager()

    with manager.get_connection('statement-metrics') as a, manager.get_connection('query-activity') as b:
        assert a is not b

    assert mock_connect.call_count == 2


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_close_key_only_closes_target(mock_connect):
    conn_a, conn_b = _make_conn('a'), _make_conn('b')
    mock_connect.side_effect = [conn_a, conn_b]
    _, manager = _make_manager()

    with manager.get_connection('a'):
        pass
    with manager.get_connection('b'):
        pass

    manager.close('a')

    conn_a.close.assert_called_once()
    conn_b.close.assert_not_called()
    assert not manager.has_connection('a')
    assert manager.has_connection('b')


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_close_all_closes_all_and_blocks_new_acquisitions(mock_connect):
    conn_a, conn_b = _make_conn('a'), _make_conn('b')
    mock_connect.side_effect = [conn_a, conn_b]
    _, manager = _make_manager()

    with manager.get_connection('a'):
        pass
    with manager.get_connection('b'):
        pass

    manager.close_all()

    conn_a.close.assert_called_once()
    conn_b.close.assert_called_once()
    assert not manager.has_connection('a')
    assert not manager.has_connection('b')

    with pytest.raises(RuntimeError, match='closed'):
        with manager.get_connection('a'):
            pass
    with pytest.raises(RuntimeError, match='closed'):
        with manager.open_connection():
            pass


@pytest.mark.parametrize(
    'close_side_effect',
    [
        pytest.param(None, id='close_succeeds'),
        pytest.param(pymysql.err.Error('Already closed'), id='close_already_closed'),
    ],
)
@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_closes_connection_when_session_setup_fails(mock_connect, close_side_effect):
    conn = _make_conn('conn')
    conn.cursor.return_value.execute.side_effect = pymysql.err.OperationalError(2013, 'Lost connection')
    conn.close.side_effect = close_side_effect
    mock_connect.return_value = conn
    _, manager = _make_manager()

    with pytest.raises(pymysql.err.OperationalError, match='Lost connection'):
        with manager.get_connection('statement-metrics'):
            pass

    conn.close.assert_called_once()
    assert not manager.has_connection('statement-metrics')


@pytest.mark.parametrize(
    'version, expect_explain_format_pin',
    [
        pytest.param(None, False, id='unknown_version'),
        pytest.param(MySQLVersion('8.0.35', 'MySQL', ''), False, id='mysql_8_0'),
        pytest.param(MySQLVersion('8.3.0', 'MySQL', ''), True, id='mysql_8_3'),
        pytest.param(MySQLVersion('9.5.0', 'MySQL', ''), True, id='mysql_9_5'),
        pytest.param(MySQLVersion('11.4.0', 'MariaDB', ''), False, id='mariadb'),
    ],
)
@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_applies_session_variables_for_server_version(mock_connect, version, expect_explain_format_pin):
    conn = _make_conn('conn')
    mock_connect.return_value = conn
    _, manager = _make_manager(version=version)

    with manager.open_connection():
        pass

    expected_calls = [call("SET AUTOCOMMIT=1"), call("SET LOCK_WAIT_TIMEOUT=5")]
    if expect_explain_format_pin:
        expected_calls.append(call("SET SESSION explain_json_format_version=1"))
    assert conn.cursor.return_value.execute.call_args_list == expected_calls


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_per_key_locks_do_not_block_unrelated_keys(mock_connect):
    started = threading.Event()
    release = threading.Event()
    slow_conn, fast_conn = _make_conn('slow'), _make_conn('fast')

    def fake_connect(**kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(timeout=5)
            return slow_conn
        return fast_conn

    mock_connect.side_effect = fake_connect
    _, manager = _make_manager()

    def slow_acquire():
        with manager.get_connection('slow-job'):
            pass

    t = threading.Thread(target=slow_acquire)
    t.start()
    assert started.wait(timeout=5)

    # Acquiring a different key must succeed while `slow-job` is still blocked in connect().
    with manager.get_connection('fast-job') as conn:
        assert conn is fast_conn

    release.set()
    t.join(timeout=5)
    assert not t.is_alive()


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_refreshes_token_on_reconnect(mock_connect):
    provider = FakeTokenProvider(ttl_seconds=0, skew_seconds=0)
    args = MySQLConnectionArgs(host='h', port=3306, user='u', password='static', token_provider=provider)
    check, _ = _make_manager()
    manager = MySQLConnectionManager(check, args, ping_interval=0.0)

    dead, alive = _make_conn('dead'), _make_conn('alive')
    dead.ping.side_effect = Exception("connection lost")
    mock_connect.side_effect = [dead, alive]

    with manager.get_connection('statement-metrics') as first:
        assert first is dead
    with manager.get_connection('statement-metrics') as second:
        assert second is alive

    assert provider.calls == 2
    assert mock_connect.call_args_list[0].kwargs['password'] == 'token1'
    assert mock_connect.call_args_list[1].kwargs['password'] == 'token2'


@pytest.mark.parametrize(
    'error, rejected_after, expected_retry_password',
    [
        pytest.param(pymysql.err.OperationalError(1045, 'Access denied'), 300, 'token2', id='access_denied_refetches'),
        pytest.param(pymysql.err.OperationalError(1045, 'Access denied'), 10, 'token1', id='access_denied_cooldown'),
        pytest.param(pymysql.err.OperationalError(2003, "Can't connect"), 300, 'token1', id='network_error_keeps'),
    ],
)
@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_invalidates_token_on_access_denied(mock_connect, error, rejected_after, expected_retry_password):
    clock = [1000.0]
    provider = FakeTokenProvider(ttl_seconds=900)
    args = MySQLConnectionArgs(host='h', port=3306, user='u', token_provider=provider)
    check, _ = _make_manager()
    manager = MySQLConnectionManager(check, args)
    mock_connect.side_effect = [_make_conn('first'), error, _make_conn('retry')]

    with patch('datadog_checks.mysql.connections.time.time', side_effect=lambda: clock[0]):
        with manager.open_connection():
            pass
        clock[0] += rejected_after
        with pytest.raises(pymysql.err.OperationalError):
            with manager.open_connection():
                pass
        with manager.open_connection():
            pass

    assert mock_connect.call_args_list[2].kwargs['password'] == expected_retry_password


# ---------------------------------------------------------------------------
# Check wiring
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'region, role_arn, token',
    [
        pytest.param('us-east-1', None, "iam_token_123", id='no_role_arn'),
        pytest.param('us-east-1', 'arn:aws:iam::123456789012:role/DatadogRole', "iam_token_456", id='with_role_arn'),
        pytest.param(None, None, "iam_token_789", id='omitted_region'),
    ],
)
@patch('datadog_checks.mysql.aws.generate_rds_iam_token')
def test_build_connection_args_with_aws_managed_auth(mock_generate_token, region, role_arn, token):
    mock_generate_token.return_value = token
    managed_authentication = {'enabled': True}
    if role_arn is not None:
        managed_authentication['role_arn'] = role_arn
    aws_config = {
        'managed_authentication': managed_authentication,
        'instance_endpoint': 'mydb.us-east-1.rds.amazonaws.com',
    }
    if region is not None:
        aws_config['region'] = region
    instance = {
        'host': 'mydb.us-east-1.rds.amazonaws.com',
        'port': 3306,
        'user': 'datadog',
        'aws': aws_config,
    }

    check = MySql(common.CHECK_NAME, {}, [instance])
    kwargs = check.build_connection_args().as_kwargs()

    assert kwargs['user'] == 'datadog'
    assert kwargs['password'] == token
    mock_generate_token.assert_called_once_with(
        host='mydb.us-east-1.rds.amazonaws.com',
        port=3306,
        username='datadog',
        region=region,
        role_arn=role_arn,
    )


@pytest.mark.parametrize(
    'instance',
    [
        pytest.param(
            {'host': 'localhost', 'port': 3306, 'user': 'datadog', 'pass': 'my_password'},
            id='no_aws_config',
        ),
        pytest.param(
            {
                'host': 'mydb.us-east-1.rds.amazonaws.com',
                'port': 3306,
                'user': 'datadog',
                'pass': 'my_password',
                'aws': {
                    'managed_authentication': {'enabled': False},
                    'region': 'us-east-1',
                    'instance_endpoint': 'mydb.us-east-1.rds.amazonaws.com',
                },
            },
            id='explicitly_disabled',
        ),
    ],
)
def test_build_connection_args_without_managed_auth(instance):
    check = MySql(common.CHECK_NAME, {}, [instance])
    kwargs = check.build_connection_args().as_kwargs()

    assert kwargs['user'] == 'datadog'
    assert kwargs['password'] == 'my_password'


# ---------------------------------------------------------------------------
# _connect() behavior
# ---------------------------------------------------------------------------


def _basic_instance():
    return {
        'host': 'localhost',
        'username': 'dog',
        'password': 'dog',
        'port': 13306,
        'disable_generic_tags': True,
    }


@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_connect_emits_ok_and_closes_ephemeral_connection(mock_connect, aggregator):
    first, second = _make_conn('first'), _make_conn('second')
    mock_connect.side_effect = [first, second]
    check = MySql(common.CHECK_NAME, {}, [_basic_instance()])
    check._resolved_hostname = 'stubbed.hostname'

    with check._connect() as conn:
        assert conn is first
    with check._connect() as conn:
        assert conn is second

    assert mock_connect.call_count == 2
    first.close.assert_called_once()
    second.close.assert_called_once()
    aggregator.assert_service_check('mysql.can_connect', status=MySql.OK, count=2)


@pytest.mark.parametrize(
    'connection_args, expect_warning',
    [
        pytest.param(MySQLConnectionArgs(host='h', port=3306, user='u', password='p'), True, id='preferred_default'),
        pytest.param(
            MySQLConnectionArgs(host='h', port=3306, user='u', password='p', ssl={'ca': '/ca.pem'}),
            False,
            id='explicit_ssl_configured',
        ),
        pytest.param(
            MySQLConnectionArgs(host='h', port=3306, user='u', password='p', ssl_disabled=True),
            False,
            id='ssl_disabled',
        ),
    ],
)
@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_manager_logs_tls_handshake_hint_on_preferred_ssl_error(mock_connect, connection_args, expect_warning):
    err = pymysql.err.OperationalError(2003, "Can't connect to MySQL server")
    err.original_exception = ssl.SSLError('[SSL: WRONG_VERSION_NUMBER] wrong version number')
    mock_connect.side_effect = err
    check, manager = _make_manager(connection_args)

    with pytest.raises(pymysql.err.OperationalError):
        with manager.open_connection():
            pass

    warned = any('ssl.mode: disabled' in str(call_args.args[0]) for call_args in check.log.warning.call_args_list)
    assert warned is expect_warning


@pytest.mark.parametrize(
    'error_code, message, extra_instance, expected_warning_substring',
    [
        pytest.param(1045, "Access denied for user", {}, 'no SSL configuration', id='access_denied_without_ssl'),
        pytest.param(
            1045,
            "Access denied for user",
            {'ssl': {'mode': 'disabled'}},
            'with TLS disabled',
            id='access_denied_with_ssl_disabled',
        ),
        pytest.param(
            1045,
            "Access denied for user",
            {'sock': '/tmp/mysql.sock'},
            'with TLS disabled',
            id='access_denied_with_unix_socket_default',
        ),
        pytest.param(
            1045, "Access denied for user", {'ssl': {'ca': '/ca.pem'}}, None, id='access_denied_with_ssl_configured'
        ),
        pytest.param(
            1045,
            "Access denied for user",
            {'ssl': {'mode': 'required'}},
            None,
            id='access_denied_with_ssl_required',
        ),
        pytest.param(2003, "Can't connect to MySQL server", {}, None, id='connection_refused'),
    ],
)
@patch('datadog_checks.mysql.connections.pymysql.connect')
def test_connect_critical_service_check(
    mock_connect, aggregator, error_code, message, extra_instance, expected_warning_substring
):
    mock_connect.side_effect = pymysql.err.OperationalError(error_code, message)
    instance = {**_basic_instance(), **extra_instance}
    check = MySql(common.CHECK_NAME, {}, [instance])
    check._resolved_hostname = 'stubbed.hostname'
    check.log = Mock()

    with pytest.raises(pymysql.err.OperationalError):
        with check._connect():
            pass

    aggregator.assert_service_check('mysql.can_connect', status=MySql.CRITICAL)
    warnings = [str(call_args.args[0]) for call_args in check.log.warning.call_args_list]
    if expected_warning_substring is None:
        assert not any('Access denied error (1045)' in w for w in warnings)
    else:
        assert any(expected_warning_substring in w for w in warnings)
