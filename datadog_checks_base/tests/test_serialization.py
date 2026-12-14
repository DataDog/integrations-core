# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Callable
from typing import Any

import pytest

from datadog_checks.base.utils import serialization
from datadog_checks.base.utils.format import json


@pytest.mark.parametrize('payload', ['{"message":"caf\u00e9"}', b'{"message":"caf\xc3\xa9"}'])
def test_from_json(payload: str | bytes):
    assert serialization.from_json(payload) == {'message': 'caf\u00e9'}


def test_to_json():
    encoded = serialization.to_json({'b': 2, 'a': 1}, **serialization.sort_keys_kwargs)
    assert isinstance(encoded, str)
    assert encoded == '{"a": 1, "b": 2}'


def test_to_json_default():
    encoded = serialization.to_json({'values': {1, 2}}, default=sorted)
    assert serialization.from_json(encoded) == {'values': [1, 2]}


@pytest.mark.parametrize('decode', [serialization.from_json, serialization.json.loads, json.decode])
def test_decode_preserves_keys_across_calls(decode: Callable[[str | bytes], Any]):
    # Regression for the key-cache corruption disclosed at
    # https://blog.trailofbits.com/2026/12/10/unpatched-critical-vulnerabilities-in-orjson/
    assert decode(b'{"admin":false}') == {'admin': False}
    assert decode(b'{"group:tkim2bobgfja6gmln7n":true}') == {'group:tkim2bobgfja6gmln7n': True}
    assert decode(b'{"admin":false,"group:tkim2bobgfja6gmln7n":true}') == {
        'admin': False,
        'group:tkim2bobgfja6gmln7n': True,
    }
