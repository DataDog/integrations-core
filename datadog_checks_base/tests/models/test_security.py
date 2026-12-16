# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""
Tests for security validation of configuration fields marked with `require_trusted_provider: true`.
"""

import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.utils.models.validation.security import SecurityConfig

from .config_models import ConfigMixin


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


# --------------------------------------------------------------------------- #
# auth_token file reader is gated at the HTTP client chokepoint, so checks that
# do not load config models (e.g. the generic OpenMetrics check) are covered.
# --------------------------------------------------------------------------- #
class ModelLessCheck(AgentCheck):
    """An AgentCheck that does not load config models, like the v1 OpenMetrics base."""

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


def auth_token_file_reader(path):
    return {
        'reader': {'type': 'file', 'path': str(path)},
        'writer': {'type': 'header', 'name': 'Authorization', 'value': 'Bearer <TOKEN>'},
    }


def read_auth_token(check):
    """Build the check's HTTP client and read its auth token, as the first request does."""
    http = check.create_http_client()
    http.handle_auth_token(method='get', url='http://localhost', default_options=http.options)
    return http.options['headers'].get('Authorization')


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / 'token'
    path.write_text('secret')
    return path


def test_create_http_client_tolerates_check_without_instance():
    """A check constructed with no instance (e.g. SquidCheck(name, {}, {})) must still build its client."""
    # An empty instances list leaves self.instance as None, like SquidCheck(name, {}, {}) in CI.
    check = ModelLessCheck('test', {}, [])

    check.create_http_client()


def test_auth_token_file_reader_blocked_from_untrusted_provider_without_config_models(token_file):
    """The generic OpenMetrics check never loads config models, so auth_token must be gated before it is read."""
    instance = {'auth_token': auth_token_file_reader(token_file)}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = ModelLessCheck('test', {}, [instance], security_config=security_config)

    with pytest.raises(ConfigurationError, match="auth_token.*not allowed from untrusted provider"):
        read_auth_token(check)


@pytest.mark.parametrize(
    'provider, allowlisted',
    [pytest.param('file', False, id='trusted provider'), pytest.param('kubernetes', True, id='allowlisted')],
)
def test_auth_token_allowed_at_http_client(token_file, provider, allowlisted):
    instance = {'auth_token': auth_token_file_reader(token_file)}
    security_config = SecurityConfig(
        check_name='test',
        provider=provider,
        ignore_untrusted_file_params=True,
        file_paths_allowlist=[str(token_file.parent)] if allowlisted else [],
    )
    check = ModelLessCheck('test', {}, [instance], security_config=security_config)

    assert read_auth_token(check) == 'Bearer secret'


class InitHttpCheck(AgentCheck):
    """Configures its HTTP client in `__init__`, before the Agent assigns `provider` (like Marathon)."""

    def __init__(self, name, init_config, instances):
        super().__init__(name, init_config, instances)
        self.http.options['timeout'] = (5, 5)

    def check(self, _):
        pass


def test_auth_token_validated_with_provider_assigned_after_init(datadog_agent, monkeypatch, token_file):
    """Building the client in `__init__` must not judge the config before the Agent assigns its provider."""
    monkeypatch.setitem(datadog_agent._config, 'integration_ignore_untrusted_file_params', True)
    monkeypatch.setitem(datadog_agent._config, 'integration_trusted_providers', ['file'])
    check = InitHttpCheck('test', {}, [{'auth_token': auth_token_file_reader(token_file)}])
    check.provider = 'file'

    assert check.http.options['timeout'] == (5, 5)
    http = check.http
    http.handle_auth_token(method='get', url='http://localhost', default_options=http.options)
    assert http.options['headers']['Authorization'] == 'Bearer secret'


def test_security_config_reflects_provider_assigned_after_early_access():
    """An early `security_config` read must not pin the empty provider the check has before assignment."""
    check = AgentCheck('test', {}, [{}])
    assert check.security_config.provider == ''

    check.provider = 'kubernetes'

    assert check.security_config.provider == 'kubernetes'
