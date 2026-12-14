# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable


def decode(s: str | bytes) -> Any:
    return json.loads(s)


def encode(obj: Any, *, sort_keys: bool = False, default: Callable[[Any], Any] | None = None) -> str:
    return json.dumps(obj, sort_keys=sort_keys, separators=(',', ':'), default=default, ensure_ascii=False)


def encode_bytes(obj: Any, *, sort_keys: bool = False, default: Callable[[Any], Any] | None = None) -> bytes:
    return encode(obj, sort_keys=sort_keys, default=default).encode()
