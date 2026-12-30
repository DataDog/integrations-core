# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import os
from collections.abc import Callable
from typing import Any

from datadog_checks.dev.fs import read_file_binary

APISERVER_INSTANCE_BEARER_TOKEN = "XXX"
HERE = os.path.dirname(os.path.abspath(__file__))

METRICS_URL = 'https://localhost:443/metrics'
SLIS_URL = METRICS_URL + '/slis'


def serve_fixture(fake_http_response: Callable[..., Any], fixture_path: str) -> None:
    """Serve the fixture on both endpoints: the check probes the SLI endpoint on its first run and scrapes both."""
    content = read_file_binary(fixture_path)
    for url in (METRICS_URL, SLIS_URL):
        fake_http_response(url, content, headers={'Content-Type': 'text/plain'})
