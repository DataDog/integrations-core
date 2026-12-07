# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from urllib.parse import urlparse

if TYPE_CHECKING:
    from .instance import InstanceConfig


def check_instance(model: InstanceConfig) -> InstanceConfig:
    # A malformed URL is only detected per request, where it is reported as the API being unreachable.
    parsed_url = urlparse(model.prefect_url)
    if parsed_url.scheme == 'unix':
        # The HTTP client accepts the socket as either an absolute path or a percent-encoded authority.
        valid_url = bool(parsed_url.netloc) or (parsed_url.path.startswith('/') and parsed_url.path != '/')
    else:
        valid_url = parsed_url.scheme in ('http', 'https') and bool(parsed_url.netloc)
    if not valid_url:
        raise ValueError(
            '`prefect_url` must be an HTTP(S) URL with a host (e.g. `http://localhost:4200/api`) '
            'or a Unix socket URL (e.g. `unix:///run/prefect.sock/api`)'
        )

    if model.prefect_userpass is not None:
        if model.username is not None or model.password is not None:
            raise ValueError('`prefect_userpass` cannot be combined with `username` or `password`')
        if cast(str, model.auth_type).lower() != 'basic':
            raise ValueError('`prefect_userpass` requires `auth_type: basic`')

    return model
