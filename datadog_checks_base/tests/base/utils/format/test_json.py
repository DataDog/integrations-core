# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Callable

import pytest

from datadog_checks.base.utils.format import json


def test_encode_str():
    obj = {'b': 2, 'a': 1}
    encoded = json.encode(obj)
    assert encoded == '{"b":2,"a":1}'
    decoded = json.decode(encoded)
    assert obj == decoded


def test_encode_bytes():
    obj = {'b': 2, 'a': 1}
    encoded = json.encode_bytes(obj)
    assert encoded == b'{"b":2,"a":1}'
    decoded = json.decode(encoded)
    assert obj == decoded


def test_sort_keys():
    obj = {'b': 2, 'a': 1}
    encoded = json.encode(obj, sort_keys=True)
    assert encoded == '{"a":1,"b":2}'


@pytest.mark.parametrize('encode', [json.encode, json.encode_bytes])
def test_default(encode: Callable[..., str | bytes]):
    encoded = encode({'values': {1, 2}}, default=sorted)
    assert json.decode(encoded) == {'values': [1, 2]}


@pytest.mark.parametrize('encode', [json.encode, json.encode_bytes])
def test_unicode_round_trip(encode: Callable[..., str | bytes]):
    obj = {'message': 'caf\u00e9 \u2615'}
    encoded = encode(obj)
    expected = '{"message":"caf\u00e9 \u2615"}'
    assert encoded == (expected.encode('utf-8') if isinstance(encoded, bytes) else expected)
    assert json.decode(encoded) == obj
