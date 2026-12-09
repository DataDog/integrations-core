# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import copy

import pytest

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
    'ssl_option, expected_ssl, expected_ssl_disabled',
    [
        pytest.param({'disabled': True}, None, True, id='disabled_only'),
        pytest.param({'disabled': False}, None, None, id='disabled_false_only'),
        pytest.param({'ca': '/ca.pem', 'disabled': True}, None, True, id='disabled_overrides_ca'),
        pytest.param({'ca': '/ca.pem', 'disabled': False}, {'ca': '/ca.pem'}, None, id='ca_with_disabled_false'),
        pytest.param(
            {'ca': '/ca.pem', 'check_hostname': False}, {'ca': '/ca.pem', 'check_hostname': False}, None, id='ca_only'
        ),
    ],
)
def test_connection_with_ssl_options(ssl_option, expected_ssl, expected_ssl_disabled):
    instance = {'host': 'localhost', 'user': 'ddog', 'pass': 'pwd', 'ssl': ssl_option}
    check = MySql(common.CHECK_NAME, {}, [instance])

    connection_args = check.build_connection_args().as_kwargs()

    assert connection_args['ssl'] == expected_ssl
    if expected_ssl_disabled is None:
        assert 'ssl_disabled' not in connection_args
    else:
        assert connection_args['ssl_disabled'] is expected_ssl_disabled
