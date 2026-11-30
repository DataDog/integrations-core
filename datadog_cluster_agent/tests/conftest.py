# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
from copy import deepcopy

import pytest

from datadog_checks.dev.fs import read_file_binary

INSTANCE = {'prometheus_url': 'http://localhost:5000/metrics'}


@pytest.fixture(scope='session')
def dd_environment():
    yield deepcopy(INSTANCE)


@pytest.fixture
def instance():
    return deepcopy(INSTANCE)


@pytest.fixture()
def mock_metrics_endpoint(fake_http_response):
    f_name = os.path.join(os.path.dirname(__file__), 'fixtures', 'metrics.txt')
    fake_http_response(INSTANCE['prometheus_url'], read_file_binary(f_name), headers={'Content-Type': 'text/plain'})
