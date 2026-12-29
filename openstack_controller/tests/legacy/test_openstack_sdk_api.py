# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import os
from logging import getLogger

import pytest
from pytest_mock import MockerFixture

from datadog_checks.base.stubs.http import FakeHTTPClient
from datadog_checks.openstack_controller.legacy.api import OpenstackSDKApi
from datadog_checks.openstack_controller.legacy.exceptions import (
    AuthenticationNeeded,
    KeystoneUnreachable,
    MissingNeutronEndpoint,
    MissingNovaEndpoint,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(
        os.environ.get('OPENSTACK_E2E_LEGACY') is None or os.environ.get('OPENSTACK_E2E_LEGACY') == 'false',
        reason='Legacy test',
    ),
]


@pytest.mark.parametrize(
    ('method', 'service', 'missing_error'),
    [
        ('get_keystone_endpoint', 'keystone', KeystoneUnreachable),
        ('get_nova_endpoint', 'nova', MissingNovaEndpoint),
        ('get_neutron_endpoint', 'neutron', MissingNeutronEndpoint),
    ],
)
def test_api_health_uses_keystone_endpoint_records(
    mocker: MockerFixture, method: str, service: str, missing_error: type[Exception]
):
    """Data endpoint changes must not replace legacy health checks' Keystone record lookups."""
    api = OpenstackSDKApi(getLogger(__name__), FakeHTTPClient())
    api.connection = mocker.Mock()
    api.connection.get_service.return_value = {'id': 'service-id'}
    internal_record = 'https://identity.example.test/v3/endpoints/internal'
    public_record = 'https://identity.example.test/v3/endpoints/public'
    api.connection.search_endpoints.side_effect = [
        [],
        [
            {'interface': 'internal', 'links': {'self': internal_record}},
            {'interface': 'public', 'links': {'self': public_record}},
        ],
    ]
    get_endpoint = getattr(api, method)

    with pytest.raises(missing_error):
        get_endpoint()
    assert get_endpoint() == public_record
    assert get_endpoint() == public_record
    api.connection.get_service.assert_called_once_with(service)
    assert api.connection.search_endpoints.call_args_list == [mocker.call(filters={'service_id': 'service-id'})] * 2


def test_projects_stay_on_keystone(mocker: MockerFixture):
    """Project discovery still needs the SDK authentication scope, not Nova or Neutron."""
    api = OpenstackSDKApi(getLogger(__name__), FakeHTTPClient())
    with pytest.raises(AuthenticationNeeded):
        api.get_projects()
    api.connection = mocker.Mock()
    api.connection.search_projects.return_value = [{'id': 'id', 'name': 'monitoring'}]

    assert api.get_projects() == [{'id': 'id', 'name': 'monitoring'}]
    assert api.get_projects() == [{'id': 'id', 'name': 'monitoring'}]
    api.connection.search_projects.assert_called_once_with()
