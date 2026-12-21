# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from datadog_checks.base.errors import ConfigurationError

DEFAULT_TRUSTED_PROVIDERS: tuple[str, ...] = ('file', 'remote-config')

# Raw SQL that QueryManager executes. A path allowlist cannot apply, so any value from an untrusted provider is refused.
QUERY_FIELDS = frozenset(['custom_queries', 'global_custom_queries'])

# Fields whose value the check splits on whitespace into a program and its arguments, then executes.
# A path allowlist cannot judge a whole command line, so these get command-line semantics below,
# whether or not `integration_ignore_untrusted_file_params` is on.
COMMAND_LINE_FIELDS = frozenset(
    [
        'ceph_cmd',  # ceph
        'fluentd',  # fluentd
        'gstatus_path',  # glusterfs
        'gunicorn',  # gunicorn
        'nfsiostat_path',  # nfsstat
        'nodetool',  # cassandra_nodetool
        'tibemsadmin',  # tibco_ems
        'varnishadm',  # varnish
        'varnishstat',  # varnish
    ]
)


COMMAND_LINE_RULE = (
    'an untrusted provider may only set a single allowlisted program as an absolute path, without arguments. '
    'Set this field from a trusted provider or exclude the check.'
)


def _split_command_line(value: str) -> list[str]:
    """Split a command-line field into argv the way the checks that execute it do (`str.split()`)."""
    return value.split()


@dataclass
class SecurityConfig:
    """Security configuration for integration file path validation."""

    check_name: str = ''
    provider: str = ''
    ignore_untrusted_file_params: bool = False
    file_paths_allowlist: list[str] = field(default_factory=list)
    trusted_providers: list[str] = field(default_factory=lambda: list(DEFAULT_TRUSTED_PROVIDERS))
    excluded_checks: list[str] = field(default_factory=list)

    def is_enabled(self) -> bool:
        """Return whether file path security enforcement is enabled."""
        return self.ignore_untrusted_file_params

    def is_provider_trusted(self, provider: str) -> bool:
        """Return whether the given provider is in the trusted providers list."""
        return provider in self.trusted_providers

    def is_file_path_allowed(self, path: str) -> bool:
        """Return whether the resolved path falls under any allowed prefix directory."""
        resolved = os.path.realpath(path)
        return any(
            resolved == os.path.realpath(allowed) or resolved.startswith(os.path.realpath(allowed) + os.sep)
            for allowed in self.file_paths_allowlist
        )

    def is_check_excluded(self, check_name: str) -> bool:
        """Return whether the given check is excluded from security restrictions."""
        return check_name in self.excluded_checks


def _get_auth_token_file_paths(value: Mapping[str, object]) -> list[str]:
    """Extract file paths from an auth_token object when reader.type is 'file'."""
    reader = value.get('reader')
    if not isinstance(reader, Mapping):
        return []
    if reader.get('type') != 'file':
        return []
    paths: list[str] = []
    for key in ('path', 'private_key_path'):
        path = reader.get(key)
        if isinstance(path, str):
            paths.append(path)
    return paths


def validate_require_trusted_provider(
    field_name: str,
    value: object,
    security_config: SecurityConfig | None = None,
) -> bool:
    """
    Return True if the value is allowed based on security settings, False if it should be blocked.

    For an untrusted provider with enforcement on: `None` passes like an absent field, query fields are always
    refused, strings and lists or tuples of strings are judged against the allowlist item by item, an `auth_token`
    mapping is judged by its reader paths, and anything else fails closed.

    Command-line fields are judged this way even with enforcement off.
    """
    if security_config is None:
        return True
    # The check executes a command-line field, so the setting only relaxes file path fields.
    if not security_config.is_enabled() and field_name not in COMMAND_LINE_FIELDS:
        return True
    if security_config.is_check_excluded(security_config.check_name):
        return True
    if security_config.is_provider_trusted(security_config.provider):
        return True
    if value is None:
        # Names no file, like an absent key, which is never validated either.
        return True
    # Match the last segment so a nested query field gets the same treatment as a top-level one.
    if field_name.split('.')[-1] in QUERY_FIELDS:
        return False
    if isinstance(value, (list, tuple)):
        # A list of paths passes only if every item does.
        return all(validate_require_trusted_provider(field_name, item, security_config) for item in value)
    if isinstance(value, str):
        if field_name in COMMAND_LINE_FIELDS:
            # An untrusted provider may name an allowlisted program, but not pass it arguments:
            # any argument can change what an allowlisted program executes or reads. The program
            # must be absolute: the launcher looks a bare name up in PATH, while the allowlist would
            # resolve it against the working directory.
            argv = _split_command_line(value)
            return len(argv) == 1 and os.path.isabs(argv[0]) and security_config.is_file_path_allowed(argv[0])
        return security_config.is_file_path_allowed(value)
    # An auth_token mapping names a file only through its reader, when reader.type is 'file'.
    # field_name may be a dotted path (e.g. `rest_api_options.auth_token`) when the field is nested.
    # Mapping, not dict, so an immutable config view gets the same policy as a plain one.
    if field_name.split('.')[-1] == 'auth_token' and isinstance(value, Mapping):
        file_paths = _get_auth_token_file_paths(value)
        if file_paths:
            return all(security_config.is_file_path_allowed(p) for p in file_paths)
        return True
    return False


def check_field_trusted_provider(
    field_name: str,
    value: object,
    security_config: SecurityConfig | None,
) -> None:
    """Raise ValueError if the field value is not allowed from an untrusted provider.

    For point-of-use callers outside the config-model validator, prefer `ensure_field_trusted_provider`,
    which performs the same check but raises `ConfigurationError`.
    """
    if validate_require_trusted_provider(field_name, value, security_config):
        return
    message = f"Field '{field_name}' is not allowed from untrusted provider '{security_config.provider}'"
    if field_name in COMMAND_LINE_FIELDS:
        # The program may sit under an allowlisted directory, so say why the value was refused.
        message += f': {COMMAND_LINE_RULE}'
    raise ValueError(message)


def ensure_field_trusted_provider(field_name: str, value: object, security_config: SecurityConfig | None) -> None:
    """Raise ConfigurationError if `value` for `field_name` is not allowed from the check's config provider.

    Wraps `check_field_trusted_provider` so the ValueError -> ConfigurationError translation lives in one place
    for every point-of-use caller (the HTTP client, the OpenMetrics bearer token, the config-model fallback).
    """
    try:
        check_field_trusted_provider(field_name, value, security_config)
    except ValueError as e:
        raise ConfigurationError(str(e)) from None


def _resolve_field_path(config: object, parts: list[str]) -> Iterator[object]:
    """Yield every value addressed by a dotted path, descending mappings and lists."""
    if not parts:
        yield config
        return
    # Any Mapping, not just dict: an immutable view (`MappingProxyType`) must not skip validation.
    if isinstance(config, Mapping):
        head, *rest = parts
        if head in config:
            yield from _resolve_field_path(config[head], rest)
    elif isinstance(config, (list, tuple)):
        # A path segment addressing a collection applies to each of its items.
        for item in config:
            yield from _resolve_field_path(item, parts)


def check_secure_field_paths(
    config: Mapping[str, object],
    secure_paths: Iterable[str],
    security_config: SecurityConfig | None,
) -> None:
    """
    Validate nested secure fields addressed by dotted paths (e.g. `ssl.ca`).

    Pass the raw config, before the config model validates it. Values are looked up by key, so a parsed
    model object is not traversed. A path that does not resolve, because a key is absent or an intermediate
    value is neither a mapping nor a list, is skipped: the config model rejects the mis-shaped value.

    Every violation is reported in one `ValueError`, in path order.
    """
    errors = []
    for path in sorted(secure_paths):
        for value in _resolve_field_path(config, path.split('.')):
            try:
                check_field_trusted_provider(path, value, security_config)
            except ValueError as e:
                errors.append(str(e))
                # One message per path, even when several list items fail.
                break
    if errors:
        raise ValueError('; '.join(errors))
