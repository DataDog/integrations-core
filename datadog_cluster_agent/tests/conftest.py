# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
from copy import deepcopy

import pytest

INSTANCE = {'prometheus_url': 'http://localhost:5000/metrics'}


@pytest.fixture(scope='session')
def dd_environment():
    yield deepcopy(INSTANCE)


@pytest.fixture
def instance():
    return deepcopy(INSTANCE)


@pytest.fixture(scope='session')
def metrics_text():
    with open(os.path.join(os.path.dirname(__file__), 'fixtures', 'metrics.txt'), 'r') as f:
        return f.read()


@pytest.fixture()
def serve_metrics(fake_http_response):
    # The latest registration wins, so each call replaces the payload for the scrapes that follow.
    def serve(text):
        fake_http_response(INSTANCE['prometheus_url'], text, headers={'Content-Type': 'text/plain'})

    return serve


@pytest.fixture()
def mock_metrics_endpoint(serve_metrics, metrics_text):
    serve_metrics(metrics_text)
