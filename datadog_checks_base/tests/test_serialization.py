# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import logging

import pytest

serialization = None


@pytest.fixture(autouse=True)
def load_serialization_module(caplog):
    global serialization

    if serialization is None:
        with caplog.at_level(logging.DEBUG):
            from datadog_checks.base.utils import serialization


def test_fast_json():
    assert serialization.json.__name__ == 'meteorjson'


def test_loads_given_colliding_keys_returns_every_key():
    # Key published by Trail of Bits: upstream orjson's key cache collides it with "admin" and rewrites the
    # document. https://blog.trailofbits.com/2026/12/10/unpatched-critical-vulnerabilities-in-orjson/
    document = '{"admin": false, "group:tkim2bobgfja6gmln7n": true}'

    assert serialization.json.loads(document) == {'admin': False, 'group:tkim2bobgfja6gmln7n': True}
