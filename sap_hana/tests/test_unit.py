# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import certifi
import mock
import pytest

from datadog_checks.base import ConfigurationError
from datadog_checks.sap_hana import SapHanaCheck

from .common import PORT, SERVER, TIMEOUT

pytestmark = pytest.mark.unit


@pytest.fixture
def ignore_untrusted_file_params(datadog_agent, monkeypatch):
    monkeypatch.setitem(datadog_agent._config, 'integration_ignore_untrusted_file_params', True)
    monkeypatch.setitem(datadog_agent._config, 'integration_trusted_providers', ['file'])
    return lambda allowlist: monkeypatch.setitem(datadog_agent._config, 'integration_file_paths_allowlist', allowlist)


def check_from_provider(instance, provider='kubernetes'):
    check = SapHanaCheck('sap_hana', {}, [instance])
    # The Agent sets the provider after construction, so validation must not run in __init__.
    check.provider = provider
    return check


def error(*args, **kwargs):
    raise Exception('test')


def test_error_query(instance, dd_run_check):
    check = SapHanaCheck('sap_hana', {}, [instance])
    check.log = mock.MagicMock()

    conn = mock.MagicMock()
    cursor = mock.MagicMock()
    cursor.execute = error
    conn.cursor = lambda: cursor
    check._conn = conn

    dd_run_check(check)
    check.log.error.assert_any_call('Error querying %s: %s', 'SYS.M_DATABASE', 'test')


def test_reconnect_on_connection_failure(instance, dd_run_check, aggregator):
    def connection_error(*args, **kwargs):
        raise Exception('Lost connection to HANA server')

    check = SapHanaCheck('sap_hana', {}, [instance])
    check.log = mock.MagicMock()

    conn = mock.MagicMock()
    cursor = mock.MagicMock()
    cursor.execute = connection_error
    conn.cursor = lambda: cursor
    check._conn = conn

    dd_run_check(check)

    aggregator.assert_no_duplicate_service_checks()
    aggregator.assert_service_check("sap_hana.{}".format(SapHanaCheck.SERVICE_CHECK_CONNECT), SapHanaCheck.WARNING)
    conn.close.assert_called()
    check.log.error.assert_any_call('Error querying %s: %s', 'SYS.M_DATABASE', 'Lost connection to HANA server')

    # Assert than a connection is reattempted
    check.get_connection = mock.MagicMock()
    check.get_connection.return_value = conn
    dd_run_check(check)
    check.get_connection.assert_called()


def test_emits_critical_service_check_when_connection_flakes(instance, dd_run_check, aggregator):
    def connection_flakes(*args, **kwargs):
        raise Exception('Session has been reconnected after an error')

    check = SapHanaCheck('sap_hana', {}, [instance])
    check.log = mock.MagicMock()

    conn = mock.MagicMock()
    cursor = mock.MagicMock()
    cursor.execute = connection_flakes
    conn.cursor = lambda: cursor
    check._conn = conn

    dd_run_check(check)

    aggregator.assert_no_duplicate_service_checks()
    aggregator.assert_service_check("sap_hana.{}".format(SapHanaCheck.SERVICE_CHECK_CONNECT), SapHanaCheck.WARNING)
    check.log.error.assert_any_call(
        'Error querying %s: %s', 'SYS.M_DATABASE', 'Session has been reconnected after an error'
    )

    # Assert than a connection is not reattempted
    check.get_connection = mock.MagicMock()
    dd_run_check(check)
    check.get_connection.assert_not_called()


def test_error_unknown(instance, dd_run_check):
    def query_master_database():
        error()

    check = SapHanaCheck('sap_hana', {}, [instance])
    check.log = mock.MagicMock()

    conn = mock.MagicMock()
    cursor = mock.MagicMock()
    cursor.execute = error
    conn.cursor = lambda: cursor
    check._conn = conn

    check._default_methods.append(query_master_database)

    dd_run_check(check)
    check.log.exception.assert_any_call('Unexpected error running `%s`: %s', 'query_master_database', 'test')


def test_custom_query_configuration(instance):
    def rows_generator():
        all_rows = [[['foo', 'bar'], ['foo', 'bar']]]

        def _get_rows(_):
            if not all_rows:
                return
            return all_rows.pop()

        return _get_rows

    check = SapHanaCheck('sap_hana', {}, [instance])
    log = mock.MagicMock()
    gauge = mock.MagicMock()
    conn = mock.MagicMock()
    cursor = mock.MagicMock()
    cursor.fetchmany = rows_generator()
    conn.cursor.return_value = cursor
    check._conn = conn
    check.log = log
    check.gauge = gauge

    query = {}
    check._custom_queries = [query]

    # No query
    check.query_custom()
    log.error.assert_called_once_with('Custom query field `query` is required')
    log.reset_mock()
    cursor.fetchmany = rows_generator()

    # No columns
    query['query'] = 'foo'

    check.query_custom()
    log.error.assert_called_once_with('Custom query field `columns` is required')
    log.reset_mock()
    cursor.fetchmany = rows_generator()

    # Columns count incorrect
    query['columns'] = [{}]

    check.query_custom()
    log.error.assert_any_call('Custom query result expected %s column(s), got %s', 1, 2)
    assert log.error.call_count == 2
    log.reset_mock()
    cursor.fetchmany = rows_generator()

    # No name
    column_1 = {'name': 'baz', 'type': 'tag'}
    column_2 = {'foo': 'bar'}
    columns = [column_1, column_2]
    query['columns'] = columns

    check.query_custom()
    log.error.assert_any_call('Column field `name` is required')
    log.reset_mock()
    cursor.fetchmany = rows_generator()

    # No type
    del column_2['foo']
    column_2['name'] = 'foo'

    check.query_custom()
    log.error.assert_any_call('Column field `type` is required for column `%s`', 'foo')
    log.reset_mock()
    cursor.fetchmany = rows_generator()

    # Unknown type
    column_2['type'] = 'unknown'

    check.query_custom()
    log.error.assert_any_call('Invalid submission method `%s` for metric column `%s`', 'unknown', 'foo')
    log.reset_mock()
    cursor.fetchmany = rows_generator()

    # Non-numeric value
    column_2['type'] = 'gauge'

    check.query_custom()
    log.error.assert_any_call('Non-numeric value `%s` for metric column `%s`', 'bar', 'foo')
    log.reset_mock()
    cursor.fetchmany = rows_generator()

    gauge.assert_not_called()


def test_reported_hostname_is_server(instance):
    check = SapHanaCheck('sap_hana', {}, [instance])
    assert check.reported_hostname == instance['server']


@pytest.mark.parametrize(
    'database_identifier, tags, expected',
    [
        pytest.param(None, [], f'{SERVER}:{PORT}', id='unset-defaults-to-host-and-port'),
        pytest.param({}, [], f'{SERVER}:{PORT}', id='empty-defaults-to-host-and-port'),
        pytest.param({'template': None}, [], f'{SERVER}:{PORT}', id='null-template-defaults-to-host-and-port'),
        pytest.param({'template': '$host'}, [], SERVER, id='host'),
        pytest.param({'template': '$host:$port'}, [], f'{SERVER}:{PORT}', id='host-and-port'),
        pytest.param({'template': 'saphana_myorg_$env'}, ['env:team-a'], 'saphana_myorg_team-a', id='tag'),
        pytest.param({'template': 'saphana_myorg_$env'}, [], 'saphana_myorg_$env', id='missing-tag-left-literal'),
        pytest.param({'template': '$env'}, ['env:prod', 'env:staging'], 'prod,staging', id='multi-value-tag'),
    ],
)
def test_database_identifier(instance, database_identifier, tags, expected):
    instance['tags'] = tags
    if database_identifier is not None:
        instance['database_identifier'] = database_identifier
    check = SapHanaCheck('sap_hana', {}, [instance])
    assert check.database_identifier == expected


def test_database_identifier_is_cached(instance):
    check = SapHanaCheck('sap_hana', {}, [instance])
    assert check.database_identifier is check.database_identifier


class TestConnectionProperties:
    def test_default(self, instance):
        del instance['timeout']  # to check default value
        check = SapHanaCheck('sap_hana', {}, [instance])

        with mock.patch('datadog_checks.sap_hana.sap_hana.HanaConnection') as m:
            check.get_connection()
            m.assert_called_once_with(
                address=instance['server'],
                port=instance['port'],
                user=instance['username'],
                password=instance['password'],
                communicationTimeout=10000,
                nodeConnectTimeout=10000,
            )

    def test_defined(self, instance):
        instance = instance.copy()
        instance['timeout'] = 5
        instance['connection_properties'] = {
            'address': 'foobar',
            'nodeConnectTimeout': 1234,
            'key': 'hdbuserid',
            'sslUseDefaultTrustStore': False,
            'foo': ['bar', 'baz'],
        }
        check = SapHanaCheck('sap_hana', {}, [instance])

        with mock.patch('datadog_checks.sap_hana.sap_hana.HanaConnection') as m:
            check.get_connection()
            m.assert_called_once_with(
                address='foobar',
                port=instance['port'],
                user=instance['username'],
                password=instance['password'],
                communicationTimeout=5000,
                nodeConnectTimeout=1234,
                key='hdbuserid',
                sslUseDefaultTrustStore=False,
                foo=['bar', 'baz'],
            )

    def test_tls(self, instance):
        instance = instance.copy()
        instance['use_tls'] = True
        instance['connection_properties'] = {
            'key': 'hdbuserid',
            'sslUseDefaultTrustStore': False,
            'foo': ['bar', 'baz'],
        }
        check = SapHanaCheck('sap_hana', {}, [instance])

        with mock.patch('datadog_checks.sap_hana.sap_hana.HanaConnection') as m:
            check.get_connection()
            m.assert_called_once_with(
                address=instance['server'],
                port=instance['port'],
                user=instance['username'],
                password=instance['password'],
                communicationTimeout=TIMEOUT * 1000,
                nodeConnectTimeout=TIMEOUT * 1000,
                encrypt=True,
                sslHostNameInCertificate=instance['server'],
                sslSNIHostname=instance['server'],
                sslTrustStore=certifi.where(),
                key='hdbuserid',
                sslUseDefaultTrustStore=False,
                foo=['bar', 'baz'],
            )

    @pytest.mark.parametrize('key', ['sslKeyStore', 'sslTrustStore', 'sslkeystore', 'SSLTRUSTSTORE'])
    def test_ssl_store_blocked_from_untrusted_provider(self, instance, ignore_untrusted_file_params, key):
        ignore_untrusted_file_params([])
        instance = instance.copy()
        instance['use_tls'] = True
        instance['connection_properties'] = {key: '/arbitrary/store.pem'}
        check = check_from_provider(instance)
        with mock.patch('datadog_checks.sap_hana.sap_hana.HanaConnection'):
            with pytest.raises(ConfigurationError, match="connection_properties.{}.*not allowed".format(key)):
                check.get_connection()

    def test_ssl_store_allowed_via_allowlist(self, instance, ignore_untrusted_file_params):
        ignore_untrusted_file_params(['/etc/ssl'])
        instance = instance.copy()
        instance['use_tls'] = True
        instance['connection_properties'] = {'sslKeyStore': '/etc/ssl/store.pem'}
        check = check_from_provider(instance)
        with mock.patch('datadog_checks.sap_hana.sap_hana.HanaConnection') as m:
            check.get_connection()
            assert m.call_args.kwargs['sslKeyStore'] == '/etc/ssl/store.pem'

    def test_ssl_store_allowed_from_trusted_provider(self, instance, ignore_untrusted_file_params):
        ignore_untrusted_file_params([])
        instance = instance.copy()
        instance['use_tls'] = True
        instance['connection_properties'] = {'sslKeyStore': '/arbitrary/store.pem'}
        check = check_from_provider(instance, provider='file')
        with mock.patch('datadog_checks.sap_hana.sap_hana.HanaConnection') as m:
            check.get_connection()
            assert m.call_args.kwargs['sslKeyStore'] == '/arbitrary/store.pem'

    def test_inline_pem_store_not_validated(self, instance, ignore_untrusted_file_params):
        ignore_untrusted_file_params([])
        pem = '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n'
        instance = instance.copy()
        instance['use_tls'] = True
        instance['connection_properties'] = {'sslTrustStore': pem}
        check = check_from_provider(instance)
        with mock.patch('datadog_checks.sap_hana.sap_hana.HanaConnection') as m:
            check.get_connection()
            assert m.call_args.kwargs['sslTrustStore'] == pem
