# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import pytest

from datadog_checks.base.stubs.http import FakeHTTPClient
from datadog_checks.openstack_controller.legacy.openstack_controller_legacy import OpenStackControllerLegacyCheck
from tests.legacy.common import CHECK_NAME, CONFIG_FILE_INSTANCE


@pytest.fixture
def instance():
    return CONFIG_FILE_INSTANCE


@pytest.fixture
def check(instance):
    return OpenStackControllerLegacyCheck(CHECK_NAME, {}, [instance])


@pytest.fixture
def http_client() -> FakeHTTPClient:
    return FakeHTTPClient()
