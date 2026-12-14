"""
This module is deprecated and will begin emitting deprecation warnings after all official
integrations have migrated to the new `datadog_checks.base.utils.format.json` module.
"""

# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
from typing import Any

impl = 'stdlib'
sort_keys_kwargs = {'sort_keys': True}


def from_json(s: str | bytes, **kwargs: Any) -> Any:
    return json.loads(s, **kwargs)


def to_json(d: Any, **kwargs: Any) -> str:
    return json.dumps(d, **kwargs)


__all__ = ['from_json', 'json', 'sort_keys_kwargs', 'to_json']
