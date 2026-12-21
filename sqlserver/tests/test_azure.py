# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import struct

import pytest
from pytest_mock import MockerFixture

from datadog_checks.base import ConfigurationError
from datadog_checks.sqlserver.connection import (
    SQL_COPT_SS_ACCESS_TOKEN,
    Connection,
    SQLConnectionError,
    parse_connection_string_properties,
)


@pytest.fixture
def managed_identity_instance(instance_minimal_defaults: dict) -> dict:
    instance_minimal_defaults.pop('username')
    instance_minimal_defaults.pop('password')
    instance_minimal_defaults.update(
        {
            'managed_identity': {'client_id': 'vm-client'},
            'connector': 'odbc',
            'driver': 'ODBC Driver 18 for SQL Server',
        }
    )
    return instance_minimal_defaults


@pytest.mark.unit
@pytest.mark.parametrize(
    'scope,expected_scope',
    [
        (None, 'https://database.windows.net/.default'),
        ('https://custom.scope/.default', 'https://custom.scope/.default'),
    ],
    ids=['default-scope', 'custom-scope'],
)
def test_managed_identity_odbc_reconnect(
    managed_identity_instance: dict, mocker: MockerFixture, scope: str | None, expected_scope: str
):
    from datadog_checks.base.utils.azure import AzureAccessToken

    if scope is not None:
        managed_identity_instance['managed_identity']['identity_scope'] = scope
    connect = mocker.patch('datadog_checks.sqlserver.connection.pyodbc.connect')
    acquire = mocker.patch(
        'datadog_checks.base.utils.azure.get_azure_access_token',
        side_effect=[
            AzureAccessToken('synthetic-first', 1800),
            AzureAccessToken('synthetic-second', 1900),
        ],
    )
    connection = Connection({}, managed_identity_instance, mocker.Mock())
    for expected in ('synthetic-first', 'synthetic-second'):
        with connection.open_managed_default_connection('token-test'):
            token_bytes = expected.encode('utf-16-le')
            assert connect.call_args.kwargs['attrs_before'] == {
                SQL_COPT_SS_ACCESS_TOKEN: struct.pack('<I', len(token_bytes)) + token_bytes,
            }
            properties = parse_connection_string_properties(connect.call_args.args[0])
            assert not {'uid', 'pwd', 'authentication', 'trusted_connection'} & {key.lower() for key in properties}
    assert connect.call_count == 2
    assert acquire.call_args_list == [mocker.call(expected_scope, client_id='vm-client')] * 2


@pytest.mark.unit
def test_managed_identity_denial_is_safe_to_report(
    managed_identity_instance: dict, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
):
    from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse

    endpoint = 'http://identity.example.test/token'
    monkeypatch.setenv('IDENTITY_ENDPOINT', endpoint)
    monkeypatch.setenv('IDENTITY_HEADER', 'synthetic-header-secret')
    monkeypatch.delenv('IDENTITY_SERVER_THUMBPRINT', raising=False)
    http = FakeHTTPClient()
    http.register_response('GET', endpoint, FakeHTTPResponse(status_code=403, content=b'synthetic-response-secret'))
    mocker.patch('datadog_checks.base.utils.azure.create_http_client', return_value=http)
    connect = mocker.patch('datadog_checks.sqlserver.connection.pyodbc.connect')
    service_check = mocker.Mock()
    connection = Connection({}, managed_identity_instance, service_check)
    mocker.patch.object(connection, 'test_network_connectivity', return_value=None)

    with pytest.raises(SQLConnectionError, match='Azure token endpoint returned HTTP 403') as error:
        connection.open_db_connections('master')
    for secret in ('synthetic-header-secret', 'synthetic-response-secret'):
        assert secret not in str(error.value)
        assert secret not in service_check.call_args.args[3]
    connect.assert_not_called()


@pytest.mark.unit
def test_managed_identity_requires_client_id(managed_identity_instance: dict, mocker: MockerFixture):
    managed_identity_instance['managed_identity'] = {'identity_scope': 'https://database.windows.net/.default'}
    acquire = mocker.patch('datadog_checks.base.utils.azure.get_azure_access_token')
    connect = mocker.patch('datadog_checks.sqlserver.connection.pyodbc.connect')
    connection = Connection({}, managed_identity_instance, mocker.Mock())

    with pytest.raises(ConfigurationError, match='client_id'):
        connection.open_db_connections('master')
    acquire.assert_not_called()
    connect.assert_not_called()
