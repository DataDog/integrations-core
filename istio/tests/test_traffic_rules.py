# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import os

import pytest

from datadog_checks.dev import get_here
from datadog_checks.istio.traffic_rules import classify_error

# Captured from real sidecars, waypoints and ztunnel on Istio 1.28.10 and 1.32.2
with open(os.path.join(get_here(), 'fixtures', 'traffic', 'error_rule_vectors.json')) as f:
    VECTORS = json.load(f)


@pytest.mark.parametrize(
    'vector',
    [
        pytest.param(v, id=f'{i}-{v["case"]}-{v["observed_by"]}-details_{v["details_label"]}')
        for i, v in enumerate(VECTORS)
    ],
)
def test_captured_series(vector):
    expected = vector['expect']

    assert classify_error(vector['labels']) == (expected['error_source'], expected['error_reason'])


@pytest.mark.parametrize(
    'labels, expected',
    [
        pytest.param({'response_flags': 'RLSE'}, ('proxy', 'rate_limited'), id='rate limit service error'),
        pytest.param({'response_flags': 'NC'}, ('proxy', 'no_route'), id='no cluster'),
        pytest.param({'response_flags': 'OM'}, ('proxy', 'overload'), id='overload manager'),
        pytest.param({'response_flags': 'DF'}, ('upstream', 'dns_failure'), id='dns failure'),
        pytest.param({'response_flags': 'LR'}, ('upstream', 'connection_reset'), id='local reset'),
        pytest.param({'response_flags': 'IH'}, ('client', 'bad_request'), id='invalid header'),
        pytest.param({'response_flags': 'SI'}, ('unknown', 'timeout'), id='stream idle timeout'),
        pytest.param({'response_flags': 'LH'}, ('unknown', 'other'), id='flag without a rule'),
        pytest.param({'response_flags': 'URX,DI'}, ('none', None), id='ignored flags are not errors'),
        pytest.param({'response_flags': 'DC,UT'}, ('upstream', 'timeout'), id='rule order decides'),
        pytest.param(
            {'response_code': '500', 'response_code_details': 'other'}, ('proxy', 'other'), id='other proxy response'
        ),
        pytest.param({'response_code': 'bogus'}, ('upstream', 'error_response'), id='invalid code is an error'),
    ],
)
def test_rules_without_captured_series(labels, expected):
    labels = {'reporter': 'source', 'response_code': '200', 'response_flags': '-', **labels}

    assert classify_error(labels) == expected
