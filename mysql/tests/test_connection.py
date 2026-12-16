# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import copy
from unittest.mock import patch

import pytest

from datadog_checks.base import ConfigurationError
from datadog_checks.mysql import MySql

from . import common

pytestmark = pytest.mark.unit


def test_connection_with_defaults_file():
    file_instance = {
        'host': 'localhost',
        'port': '123',
        'user': 'ddog',
        'defaults_file': '/foo/bar',
    }
    check = MySql(common.CHECK_NAME, {}, [file_instance])
    connection_args = check.build_connection_args().as_kwargs()
    assert connection_args == {
        'autocommit': True,
        'ssl': None,
        'connect_timeout': 10,
        'read_timeout': None,
        'read_default_file': '/foo/bar',
    }
    assert 'host' not in connection_args


def test_connection_with_sock():
    file_instance = {
        'host': 'localhost',
        'port': '123',
        'user': 'ddog',
        'pass': 'pwd',
        'sock': '/foo/bar',
    }
    check = MySql(common.CHECK_NAME, {}, [file_instance])
    connection_args = check.build_connection_args().as_kwargs()
    assert connection_args == {
        'autocommit': True,
        'ssl': None,
        'ssl_disabled': True,
        'connect_timeout': 10,
        'read_timeout': None,
        'unix_socket': '/foo/bar',
        'user': 'ddog',
        'password': 'pwd',
        'port': 123,
    }


def test_connection_with_host():
    file_instance = {
        'host': 'localhost',
        'user': 'ddog',
        'pass': 'pwd',
    }
    check = MySql(common.CHECK_NAME, {}, [file_instance])
    connection_args = check.build_connection_args().as_kwargs()
    assert connection_args == {
        'autocommit': True,
        'ssl': None,
        'connect_timeout': 10,
        'read_timeout': None,
        'user': 'ddog',
        'password': 'pwd',
        'host': 'localhost',
    }


def test_connection_with_host_and_port():
    file_instance = {'host': 'localhost', 'user': 'ddog', 'pass': 'pwd', 'port': '123'}
    check = MySql(common.CHECK_NAME, {}, [file_instance])
    connection_args = check.build_connection_args().as_kwargs()
    assert connection_args == {
        'autocommit': True,
        'ssl': None,
        'connect_timeout': 10,
        'read_timeout': None,
        'user': 'ddog',
        'password': 'pwd',
        'host': 'localhost',
        'port': 123,
    }


def test_connection_with_charset(instance_basic):
    instance = copy.deepcopy(instance_basic)
    instance['charset'] = 'utf8mb4'
    check = MySql(common.CHECK_NAME, {}, [instance])

    connection_args = check.build_connection_args().as_kwargs()
    assert connection_args == {
        'autocommit': True,
        'host': common.HOST,
        'user': common.USER,
        'password': common.PASS,
        'port': common.PORT,
        'ssl': None,
        'connect_timeout': 10,
        'read_timeout': None,
        'charset': 'utf8mb4',
    }


@pytest.mark.parametrize(
    'extra_instance, ssl_option, expected_ssl, expected_ssl_disabled',
    [
        pytest.param({}, {'mode': 'disabled'}, None, True, id='mode_disabled'),
        pytest.param({}, {'mode': 'DISABLED', 'ca': '/ca.pem'}, None, True, id='mode_disabled_overrides_ca'),
        pytest.param({}, {'mode': 'preferred'}, None, None, id='mode_preferred'),
        pytest.param(
            {'sock': '/tmp/mysql.sock'},
            {'mode': 'preferred'},
            None,
            None,
            id='mode_preferred_overrides_sock_default',
        ),
        pytest.param(
            {},
            {'mode': 'required'},
            {'verify_mode': False, 'check_hostname': False},
            None,
            id='mode_required',
        ),
        pytest.param(
            {},
            {'mode': 'required', 'ca': '/ca.pem', 'cert': '/c.pem', 'key': '/k.pem'},
            {'cert': '/c.pem', 'key': '/k.pem', 'verify_mode': False, 'check_hostname': False},
            None,
            id='mode_required_keeps_client_cert_drops_ca',
        ),
        pytest.param(
            {},
            {'mode': 'verify_ca'},
            {'verify_mode': True, 'check_hostname': False},
            None,
            id='mode_verify_ca_system_ca',
        ),
        pytest.param(
            {},
            {'mode': 'verify_ca', 'ca': '/ca.pem'},
            {'ca': '/ca.pem', 'verify_mode': True, 'check_hostname': False},
            None,
            id='mode_verify_ca_explicit_ca',
        ),
        pytest.param(
            {},
            {'mode': 'verify_identity', 'ca': '/ca.pem'},
            {'ca': '/ca.pem', 'verify_mode': True, 'check_hostname': True},
            None,
            id='mode_verify_identity_explicit_ca',
        ),
        pytest.param(
            {'defaults_file': '/etc/my.cnf'},
            {'mode': 'verify_identity', 'ca': '/ca.pem'},
            {'ca': '/ca.pem', 'verify_mode': True, 'check_hostname': True},
            None,
            id='mode_verify_identity_defaults_file_with_ca',
        ),
        pytest.param(
            {},
            {'ca': '/ca.pem', 'check_hostname': False},
            {'ca': '/ca.pem', 'check_hostname': False},
            None,
            id='legacy_ca_without_mode',
        ),
        pytest.param(
            {'sock': '/tmp/mysql.sock'},
            {'ca': '/ca.pem'},
            {'ca': '/ca.pem'},
            None,
            id='legacy_ca_overrides_sock_default',
        ),
    ],
)
def test_connection_with_ssl_options(extra_instance, ssl_option, expected_ssl, expected_ssl_disabled):
    instance = {'host': 'localhost', 'user': 'ddog', 'pass': 'pwd', 'ssl': ssl_option, **extra_instance}
    check = MySql(common.CHECK_NAME, {}, [instance])
    check.load_configuration_models()

    connection_args = check.build_connection_args().as_kwargs()

    assert connection_args['ssl'] == expected_ssl
    if expected_ssl_disabled is None:
        assert 'ssl_disabled' not in connection_args
    else:
        assert connection_args['ssl_disabled'] is expected_ssl_disabled


@pytest.mark.parametrize(
    'extra_instance, ssl_option, match',
    [
        pytest.param({}, {'mode': 'invalid'}, 'Invalid `ssl.mode` value', id='unknown_mode'),
        pytest.param({}, {'mode': True}, 'Invalid `ssl.mode` value', id='non_string_mode'),
        pytest.param(
            {},
            {'mode': 'verify_identity'},
            'requires `ssl.ca`',
            id='verify_identity_without_ca',
        ),
        pytest.param(
            {'defaults_file': '/etc/my.cnf'},
            {'mode': 'verify_identity'},
            'requires `ssl.ca`',
            id='verify_identity_defaults_file_without_ca',
        ),
        pytest.param(
            {},
            {'mode': 'verify_identity', 'ca': '/ca.pem', 'check_hostname': False},
            'cannot be combined with `ssl.check_hostname: false`',
            id='verify_identity_with_check_hostname_false',
        ),
        pytest.param(
            {},
            {'mode': 'verify_ca', 'check_hostname': True},
            'cannot be combined with `ssl.check_hostname: true`',
            id='verify_ca_with_check_hostname_true',
        ),
        pytest.param(
            {},
            {'mode': 'required', 'check_hostname': True},
            'cannot be combined with `ssl.check_hostname: true`',
            id='required_with_check_hostname_true',
        ),
    ],
)
def test_connection_invalid_ssl_mode(extra_instance, ssl_option, match):
    instance = {'host': 'localhost', 'user': 'ddog', 'pass': 'pwd', 'ssl': ssl_option, **extra_instance}
    with pytest.raises(ConfigurationError, match=match):
        MySql(common.CHECK_NAME, {}, [instance])


@pytest.mark.parametrize(
    'cnf_content, ssl_option, expected_ssl_disabled',
    [
        pytest.param(
            '[client]\nuser=ddog\nsocket=/var/run/mysqld/mysqld.sock\n',
            None,
            True,
            id='socket_only_defaults_to_plaintext',
        ),
        pytest.param(
            '[client]\nuser=ddog\nsocket=/var/run/mysqld/mysqld.sock\nssl-ca=/etc/mysql/ca.pem\n',
            None,
            None,
            id='socket_with_ssl_ca_keeps_tls',
        ),
        pytest.param(
            '[client]\nuser=ddog\nhost=127.0.0.1\n',
            None,
            None,
            id='tcp_only_keeps_preferred',
        ),
        pytest.param(
            '[client]\nuser=ddog\nsocket=/var/run/mysqld/mysqld.sock\n',
            {'mode': 'preferred'},
            None,
            id='explicit_ssl_mode_overrides_socket_default',
        ),
    ],
)
def test_connection_defaults_file_socket_tls_default(tmp_path, cnf_content, ssl_option, expected_ssl_disabled):
    cnf = tmp_path / 'my.cnf'
    cnf.write_text(cnf_content)
    instance = {'defaults_file': str(cnf)}
    if ssl_option is not None:
        instance['ssl'] = ssl_option

    check = MySql(common.CHECK_NAME, {}, [instance])
    connection_args = check.build_connection_args().as_kwargs()

    if expected_ssl_disabled is None:
        assert 'ssl_disabled' not in connection_args
    else:
        assert connection_args['ssl_disabled'] is expected_ssl_disabled


def test_defaults_file_not_opened_before_trusted_provider_validation(tmp_path, datadog_agent, monkeypatch):
    cnf = tmp_path / 'my.cnf'
    cnf.write_text('[client]\nuser=ddog\nsocket=/var/run/mysqld/mysqld.sock\n')
    monkeypatch.setitem(datadog_agent._config, 'integration_ignore_untrusted_file_params', True)
    monkeypatch.setitem(datadog_agent._config, 'integration_trusted_providers', ['file'])

    with patch('datadog_checks.mysql.connections.pymysql.optionfile.Parser.read') as mock_read:
        check = MySql(common.CHECK_NAME, {}, [{'defaults_file': str(cnf)}])
        check.provider = 'kubelet'
        assert mock_read.call_count == 0

        with pytest.raises(ConfigurationError, match='defaults_file'):
            check.load_configuration_models()
        assert mock_read.call_count == 0


@pytest.mark.parametrize(
    'updated_cnf_content',
    [
        pytest.param(
            '[client]\nuser=ddog\nsocket=/var/run/mysqld/mysqld.sock\nssl-ca=/etc/mysql/ca.pem\n',
            id='adds_ssl_ca',
        ),
        pytest.param(
            '[client]\nuser=ddog\nhost=127.0.0.1\n',
            id='switches_to_tcp',
        ),
    ],
)
def test_defaults_file_tls_default_updates_when_file_changes(tmp_path, updated_cnf_content):
    cnf = tmp_path / 'my.cnf'
    cnf.write_text('[client]\nuser=ddog\nsocket=/var/run/mysqld/mysqld.sock\n')

    check = MySql(common.CHECK_NAME, {}, [{'defaults_file': str(cnf)}])
    assert check._connection_args.as_kwargs()['ssl_disabled'] is True

    cnf.write_text(updated_cnf_content)
    assert 'ssl_disabled' not in check._connection_args.as_kwargs()
