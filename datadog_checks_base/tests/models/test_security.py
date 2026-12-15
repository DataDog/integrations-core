# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""
Tests for security validation of configuration fields marked with `require_trusted_provider: true`.
"""

import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.models.validation.security import (
    SecurityConfig,
    check_field_trusted_provider,
    validate_require_trusted_provider,
)

from .config_models import ConfigMixin


def enforced_security_config(
    provider: str = 'kubernetes', file_paths_allowlist: list[str] | None = None
) -> SecurityConfig:
    return SecurityConfig(
        check_name='test',
        provider=provider,
        ignore_untrusted_file_params=True,
        file_paths_allowlist=['/usr/bin'] if file_paths_allowlist is None else file_paths_allowlist,
    )


@pytest.mark.parametrize(
    'value',
    [
        pytest.param('/usr/bin/sh -c id', id='shell with arguments'),
        pytest.param('/usr/bin/env python3 -c x', id='interpreter with arguments'),
        pytest.param('/usr/bin/docker exec container tool', id='documented wrapper form'),
        pytest.param('/opt/tool', id='program outside the allowlist'),
        pytest.param('   ', id='blank'),
    ],
)
def test_command_line_field_blocked_from_untrusted_provider(value):
    """An untrusted provider may only name an allowlisted program, so no argument reaches what the check executes."""
    assert not validate_require_trusted_provider('varnishstat', value, enforced_security_config())


def test_command_line_field_bare_program_blocked_from_allowlisted_working_directory(tmp_path, monkeypatch):
    """The launcher looks a bare name up in PATH, so an allowlisted working directory must not approve it."""
    monkeypatch.chdir(tmp_path)
    security_config = SecurityConfig(
        check_name='test',
        provider='kubernetes',
        ignore_untrusted_file_params=True,
        file_paths_allowlist=[str(tmp_path)],
    )
    assert not validate_require_trusted_provider('varnishstat', 'sh', security_config)


def test_command_line_field_refusal_states_the_rule():
    """A program under an allowlisted directory can still be refused, so the error must say why."""
    with pytest.raises(
        ValueError, match=r"Field 'nodetool' is not allowed .*: an untrusted provider may only set a single"
    ):
        check_field_trusted_provider('nodetool', '/usr/bin/docker exec cassandra nodetool', enforced_security_config())


def test_command_line_field_allowlisted_program_allowed_from_untrusted_provider(tmp_path):
    # A platform-native absolute path: on Windows, `/usr/bin/...` has no drive and is not absolute.
    program = str(tmp_path / 'varnishstat')
    security_config = enforced_security_config(file_paths_allowlist=[str(tmp_path)])
    assert validate_require_trusted_provider('varnishstat', f' {program} ', security_config)


@pytest.mark.parametrize(
    'security_config',
    [
        pytest.param(enforced_security_config(provider='file'), id='trusted provider'),
        pytest.param(SecurityConfig(check_name='test', provider='kubernetes'), id='enforcement off'),
    ],
)
def test_command_line_field_arguments_allowed_when_not_enforced(security_config):
    """Documented setups that pass arguments, such as `docker exec`, keep working from trusted configuration."""
    assert validate_require_trusted_provider(
        'varnishstat', '/usr/bin/docker exec container varnishstat', security_config
    )


def test_path_field_keeps_path_semantics():
    """Only command-line fields are split: a path field is still judged as one path, spaces included."""
    assert validate_require_trusted_provider('tls_cert', '/usr/bin/a b', enforced_security_config())


class Check(AgentCheck, ConfigMixin):
    """Test check that allows injecting security configuration."""

    def __init__(self, name, init_config, instances, security_config=None):
        super().__init__(name, init_config, instances)
        self._injected_security_config = security_config

    @property
    def security_config(self):
        if self._injected_security_config is not None:
            return self._injected_security_config
        return super().security_config

    def check(self, _):
        pass


def test_secure_field_blocked_from_untrusted_provider(dd_run_check):
    """Secure fields from untrusted providers are blocked."""
    # Arrange
    instance = {'tls_cert': '/etc/ssl/cert.pem'}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    # Act & Assert
    with pytest.raises(Exception, match="(?s)ConfigurationError.*tls_cert.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_secure_field_allowed_from_trusted_provider(dd_run_check):
    """Secure fields from trusted providers are allowed."""
    # Arrange
    instance = {'tls_cert': '/etc/ssl/cert.pem'}
    security_config = SecurityConfig(check_name='test', provider='file', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    # Act
    dd_run_check(check)

    # Assert
    assert check.config.tls_cert == '/etc/ssl/cert.pem'


def test_secure_field_allowed_when_security_disabled(dd_run_check):
    """Secure fields are allowed from any provider when security is disabled."""
    # Arrange
    instance = {'tls_cert': '/etc/ssl/cert.pem'}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=False)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    # Act
    dd_run_check(check)

    # Assert
    assert check.config.tls_cert == '/etc/ssl/cert.pem'


def test_non_secure_field_allowed_from_any_provider(dd_run_check):
    """Non-secure fields are allowed regardless of provider."""
    # Arrange
    instance = {'timeout': 30}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    # Act
    dd_run_check(check)

    # Assert
    assert check.config.timeout == 30


def test_fallback_global_secure_field_blocked_from_untrusted_provider(dd_run_check):
    """Fields in GLOBAL_SECURE_FIELDS but not in the model's SECURE_FIELD_NAMES are caught by the fallback."""
    instance = {'tls_private_key': '/etc/ssl/key.pem'}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match="(?s)ConfigurationError.*tls_private_key.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_fallback_legacy_ssl_alias_blocked_from_untrusted_provider(dd_run_check):
    """Legacy ssl_* aliases are not model fields but are caught by the GLOBAL_SECURE_FIELDS fallback."""
    instance = {'ssl_crlfile': '/etc/ssl/crl.pem'}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match="(?s)ConfigurationError.*ssl_crlfile.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_fallback_legacy_raw_alias_blocked_from_untrusted_provider(dd_run_check):
    """Legacy raw-instance path aliases (not model fields) are caught by the GLOBAL_SECURE_FIELDS fallback."""
    instance = {'nagios_log': '/var/log/nagios/nagios.log'}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match="(?s)ConfigurationError.*nagios_log.*not allowed from untrusted provider"):
        dd_run_check(check)


@pytest.mark.parametrize(
    'field_name',
    ['client_cert', 'client_key', 'client_cert_file', 'private_key_file', 'ca_bundle_file', 'cacert'],
)
def test_fallback_legacy_remapper_alias_blocked_from_untrusted_provider(dd_run_check, field_name):
    """Legacy HTTP_CONFIG_REMAPPER cert/key aliases are caught by the GLOBAL_SECURE_FIELDS fallback."""
    instance = {field_name: '/etc/ssl/cert.pem'}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match=f"(?s)ConfigurationError.*{field_name}.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_secure_field_allowed_via_allowlist(dd_run_check):
    """Secure fields with paths in the allowlist are allowed."""
    instance = {'tls_cert': '/etc/ssl/cert.pem'}
    security_config = SecurityConfig(
        check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, file_paths_allowlist=['/etc/ssl']
    )
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)

    assert check.config.tls_cert == '/etc/ssl/cert.pem'


def test_auth_token_blocked_from_untrusted_provider(dd_run_check):
    """Object-typed secure fields like auth_token are blocked from untrusted providers."""
    instance = {
        'auth_token': {
            'reader': {'type': 'file', 'path': '/etc/secret'},
            'writer': {'type': 'header', 'name': 'Authorization'},
        }
    }
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match="(?s)ConfigurationError.*auth_token.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_auth_token_allowed_via_allowlist(dd_run_check):
    """Object-typed secure fields are allowed when all nested file paths are in the allowlist."""
    instance = {
        'auth_token': {
            'reader': {'type': 'file', 'path': '/etc/secret'},
            'writer': {'type': 'header', 'name': 'Authorization'},
        }
    }
    security_config = SecurityConfig(
        check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, file_paths_allowlist=['/etc']
    )
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)

    assert check.config.auth_token.reader['path'] == '/etc/secret'


def test_auth_token_blocked_when_path_not_in_allowlist(dd_run_check):
    """auth_token with a file reader is blocked when the path is not covered by the allowlist."""
    instance = {
        'auth_token': {
            'reader': {'type': 'file', 'path': '/var/secrets/token'},
            'writer': {'type': 'header', 'name': 'Authorization'},
        }
    }
    security_config = SecurityConfig(
        check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, file_paths_allowlist=['/etc']
    )
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match="(?s)ConfigurationError.*auth_token.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_auth_token_private_key_path_blocked_from_untrusted_provider(dd_run_check):
    """auth_token reader.private_key_path is also checked against the allowlist."""
    instance = {
        'auth_token': {
            'reader': {'type': 'file', 'path': '/etc/secret', 'private_key_path': '/var/keys/key.pem'},
            'writer': {'type': 'header', 'name': 'Authorization'},
        }
    }
    security_config = SecurityConfig(
        check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, file_paths_allowlist=['/etc']
    )
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match="(?s)ConfigurationError.*auth_token.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_auth_token_private_key_path_allowed_via_allowlist(dd_run_check):
    """auth_token is allowed when both reader.path and reader.private_key_path are in the allowlist."""
    instance = {
        'auth_token': {
            'reader': {'type': 'file', 'path': '/etc/secret', 'private_key_path': '/etc/keys/key.pem'},
            'writer': {'type': 'header', 'name': 'Authorization'},
        }
    }
    security_config = SecurityConfig(
        check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, file_paths_allowlist=['/etc']
    )
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)

    assert check.config.auth_token.reader['private_key_path'] == '/etc/keys/key.pem'


def test_auth_token_oauth_allowed_from_untrusted_provider(dd_run_check):
    """auth_token with a non-file reader type is allowed since it has no local file paths."""
    instance = {
        'auth_token': {
            'reader': {'type': 'oauth', 'url': 'https://example.com/token', 'client_id': 'id', 'client_secret': 's'},
            'writer': {'type': 'header', 'name': 'Authorization'},
        }
    }
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)

    assert check.config.auth_token.reader['type'] == 'oauth'


def test_custom_queries_blocked_from_untrusted_provider(dd_run_check):
    """custom_queries is read as raw SQL by QueryManager, so it is blocked from untrusted providers."""
    instance = {'custom_queries': [{'query': 'SELECT usename, passwd FROM pg_shadow', 'columns': []}]}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match="(?s)ConfigurationError.*custom_queries.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_custom_queries_allowed_from_trusted_provider(dd_run_check):
    """custom_queries from a trusted provider is allowed since it has no allowlist escape."""
    instance = {'custom_queries': [{'query': 'SELECT 1', 'columns': []}]}
    security_config = SecurityConfig(check_name='test', provider='file', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)


def test_global_custom_queries_blocked_from_untrusted_provider(dd_run_check):
    """global_custom_queries lives in init_config and is blocked from untrusted providers."""
    init_config = {'global_custom_queries': [{'query': 'SELECT 1', 'columns': []}]}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', init_config, [{}], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(
        Exception, match="(?s)ConfigurationError.*global_custom_queries.*not allowed from untrusted provider"
    ):
        dd_run_check(check)


def test_global_custom_queries_allowed_from_trusted_provider(dd_run_check):
    """global_custom_queries from a trusted provider is allowed."""
    init_config = {'global_custom_queries': [{'query': 'SELECT 1', 'columns': []}]}
    security_config = SecurityConfig(check_name='test', provider='file', ignore_untrusted_file_params=True)
    check = Check('test', init_config, [{}], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)


def test_custom_queries_allowed_when_security_disabled(dd_run_check):
    """custom_queries from an untrusted provider is allowed when enforcement is disabled."""
    instance = {'custom_queries': [{'query': 'SELECT usename, passwd FROM pg_shadow', 'columns': []}]}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=False)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)


def test_custom_queries_allowed_when_check_excluded(dd_run_check):
    """custom_queries from an untrusted provider is allowed when the check is excluded."""
    instance = {'custom_queries': [{'query': 'SELECT usename, passwd FROM pg_shadow', 'columns': []}]}
    security_config = SecurityConfig(
        check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, excluded_checks=['test']
    )
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)


def test_secure_field_allowed_when_check_excluded(dd_run_check):
    """Secure fields are allowed when the check is in the excluded list."""
    instance = {'tls_cert': '/etc/ssl/cert.pem'}
    security_config = SecurityConfig(
        check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, excluded_checks=['test']
    )
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)

    assert check.config.tls_cert == '/etc/ssl/cert.pem'
