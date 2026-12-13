# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from typing import Any


def initialize_instance(values: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    host = values.get('host')
    if isinstance(host, str):
        host = host.strip()
        if not host:
            raise ValueError('`host` must not be empty.')
        if '://' in host or '/' in host or any(ch.isspace() for ch in host):
            raise ValueError('`host` must be a hostname or IP address without a URL scheme or path.')
        values['host'] = host

    api_key = values.get('api_key')
    if isinstance(api_key, str):
        api_key = api_key.strip()
        if not api_key:
            raise ValueError('`api_key` must not be empty.')
        values['api_key'] = api_key

    base_path = values.get('base_path')
    if isinstance(base_path, str):
        base_path = base_path.strip()
        if base_path:
            if not base_path.startswith('/'):
                raise ValueError('`base_path` must be empty or start with `/`.')
            if '?' in base_path or '#' in base_path or any(ch.isspace() for ch in base_path):
                raise ValueError('`base_path` must not contain query strings, fragments, or whitespace.')
            base_path = base_path.rstrip('/')
        values['base_path'] = base_path

    namespace = values.get('namespace')
    if isinstance(namespace, str):
        namespace = namespace.strip()
        if not namespace:
            raise ValueError('`namespace` must not be empty.')
        values['namespace'] = namespace

    return values
