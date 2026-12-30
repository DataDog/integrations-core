# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from pathlib import Path

import pytest
import yaml
from openstack.config import loader

from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.openstack_controller import OpenStackControllerCheck

pytestmark = pytest.mark.unit


def test_nonlegacy_named_cloud_inherits_vendor_auth_url(
    fake_http: FakeHTTPClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # An explicit clouds.yaml does not disable the SDK's default secure or vendor overlays.
    monkeypatch.setattr(loader, 'SECURE_FILES', [])
    monkeypatch.setattr(loader, 'VENDOR_FILES', [])

    auth_url = 'https://api.van2.auro.io:5000/v3'
    clouds = tmp_path / 'clouds.yaml'
    clouds.write_text(
        yaml.safe_dump(
            {'clouds': {'monitor': {'profile': 'auro', 'auth': {'username': 'monitor-user', 'password': 'fixture'}}}}
        ),
        encoding='utf-8',
    )

    check = OpenStackControllerCheck(
        'openstack_controller',
        {},
        [
            {
                'use_legacy_check_version': False,
                'openstack_cloud_name': 'monitor',
                'openstack_config_file_path': str(clouds),
            }
        ],
    )
    fake_http.register_response(
        'POST',
        f'{auth_url}/auth/tokens',
        FakeHTTPResponse(headers={'X-Subject-Token': 'token'}, json_result={'token': {}}),
    )

    check.load_configuration_models()
    check.init()
    check.api.authorize_user()

    (request,) = fake_http.requests
    assert request.options['json']['auth']['identity']['password']['user'] == {
        'name': 'monitor-user',
        'domain': {'name': 'Default'},
        'password': 'fixture',
    }
