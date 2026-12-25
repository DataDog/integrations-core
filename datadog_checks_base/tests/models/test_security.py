# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""
Tests for security validation of configuration fields marked with `require_trusted_provider: true`.
"""

from typing import Any

import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.utils.models.validation.security import (
    SecurityConfig,
    check_field_trusted_provider,
    check_secure_field_paths,
    validate_require_trusted_provider,
)
from datadog_checks.base.utils.models.validation.utils import make_immutable

from .config_models import ConfigMixin


def untrusted_security_config(**kwargs: Any) -> SecurityConfig:
    return SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, **kwargs)


def test_check_secure_field_paths_blocks_nested_field_from_untrusted_provider():
    """A nested secure field addressed by a dotted path is blocked from an untrusted provider."""
    config = {'ssl': {'ca': '/etc/ssl/ca.pem'}}
    with pytest.raises(ValueError, match="ssl.ca.*not allowed from untrusted provider"):
        check_secure_field_paths(config, frozenset(['ssl.ca']), untrusted_security_config())


@pytest.mark.parametrize(
    'config',
    [
        pytest.param({}, id='absent parent'),
        pytest.param({'ssl': {}}, id='absent key'),
        # The config model rejects this shape; the helper only validates paths that resolve.
        pytest.param({'ssl': '/etc/certs'}, id='scalar parent'),
        pytest.param({'ssl': {'ca': None}}, id='explicit null'),
    ],
)
def test_check_secure_field_paths_skips_unresolved_or_null_values(config):
    check_secure_field_paths(config, frozenset(['ssl.ca']), untrusted_security_config())


@pytest.mark.parametrize(
    'value, allowed',
    [
        pytest.param(['/etc/allowed/a.pem', '/etc/allowed/b.pem'], True, id='every item allowlisted'),
        pytest.param(['/etc/allowed/a.pem', '/etc/other/b.pem'], False, id='one item outside'),
        pytest.param(None, True, id='null'),
    ],
)
def test_list_and_null_values_follow_the_same_rule_nested_and_top_level(value, allowed):
    """A list passes only if every item does, and null names no file, for nested and top-level fields alike."""
    security_config = untrusted_security_config(file_paths_allowlist=['/etc/allowed'])
    assert validate_require_trusted_provider('custom_jar_paths', value, security_config) is allowed
    nested = lambda: check_secure_field_paths({'ssl': {'ca': value}}, frozenset(['ssl.ca']), security_config)  # noqa: E731
    if allowed:
        nested()
    else:
        with pytest.raises(ValueError, match="ssl.ca"):
            nested()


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
    assert not validate_require_trusted_provider(
        'varnishstat', value, untrusted_security_config(file_paths_allowlist=['/usr/bin'])
    )


def test_command_line_field_bare_program_blocked_from_allowlisted_working_directory(tmp_path, monkeypatch):
    """The launcher looks a bare name up in PATH, so an allowlisted working directory must not approve it."""
    monkeypatch.chdir(tmp_path)
    security_config = untrusted_security_config(file_paths_allowlist=[str(tmp_path)])
    assert not validate_require_trusted_provider('varnishstat', 'sh', security_config)


def test_command_line_field_refusal_states_the_rule():
    """A program under an allowlisted directory can still be refused, so the error must say why."""
    with pytest.raises(
        ValueError, match=r"Field 'nodetool' is not allowed .*: an untrusted provider may only set a single"
    ):
        check_field_trusted_provider(
            'nodetool',
            '/usr/bin/docker exec cassandra nodetool',
            untrusted_security_config(file_paths_allowlist=['/usr/bin']),
        )


def test_command_line_field_allowlisted_program_allowed_from_untrusted_provider(tmp_path):
    # A platform-native absolute path: on Windows, `/usr/bin/...` has no drive and is not absolute.
    program = str(tmp_path / 'varnishstat')
    security_config = untrusted_security_config(file_paths_allowlist=[str(tmp_path)])
    assert validate_require_trusted_provider('varnishstat', f' {program} ', security_config)


@pytest.mark.parametrize(
    'security_config',
    [
        pytest.param(
            SecurityConfig(check_name='test', provider='file', ignore_untrusted_file_params=True), id='trusted provider'
        ),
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
    assert validate_require_trusted_provider(
        'tls_cert', '/usr/bin/a b', untrusted_security_config(file_paths_allowlist=['/usr/bin'])
    )


@pytest.mark.parametrize(
    'value',
    [
        pytest.param([], id='empty'),
        pytest.param(['/etc/allowed/query.sql'], id='allowlisted strings'),
        pytest.param([{'query': 'SELECT 1'}], id='query'),
    ],
)
@pytest.mark.parametrize('field_name', ['custom_queries', 'options.custom_queries'])
def test_query_fields_have_no_allowlist_escape(field_name, value):
    """Raw SQL cannot be judged by a path allowlist, so any non-null value is refused, nested or not."""
    security_config = untrusted_security_config(file_paths_allowlist=['/etc/allowed'])
    assert not validate_require_trusted_provider(field_name, value, security_config)


def test_check_secure_field_paths_reports_every_violation_in_path_order():
    config = {'tls': {'cert': '/etc/a.pem'}, 'ssl': {'ca': '/etc/b.pem', 'key': '/etc/c.pem'}}
    paths = frozenset(['tls.cert', 'ssl.key', 'ssl.ca'])
    with pytest.raises(ValueError) as e:
        check_secure_field_paths(config, paths, untrusted_security_config())
    reported = [message.split("'")[1] for message in str(e.value).split('; ')]
    assert reported == ['ssl.ca', 'ssl.key', 'tls.cert']


def test_check_secure_field_paths_allows_via_allowlist():
    """A nested field whose path is in the allowlist is allowed."""
    config = {'ssl': {'ca': '/etc/ssl/ca.pem'}}
    check_secure_field_paths(
        config, frozenset(['ssl.ca']), untrusted_security_config(file_paths_allowlist=['/etc/ssl'])
    )


def test_check_secure_field_paths_allows_from_trusted_provider():
    """A nested field from a trusted provider is allowed."""
    config = {'ssl': {'ca': '/etc/ssl/ca.pem'}}
    security_config = SecurityConfig(check_name='test', provider='file', ignore_untrusted_file_params=True)
    check_secure_field_paths(config, frozenset(['ssl.ca']), security_config)


def test_check_secure_field_paths_descends_into_lists():
    """A path crossing a list of objects is validated for every item."""
    # The first item is allowlisted, so the error can only come from validating the second.
    config = {'profiles': [{'definition_file': '/etc/allowed/a.yaml'}, {'definition_file': '/etc/b.yaml'}]}
    with pytest.raises(ValueError, match="profiles.definition_file.*not allowed from untrusted provider"):
        check_secure_field_paths(
            config,
            frozenset(['profiles.definition_file']),
            untrusted_security_config(file_paths_allowlist=['/etc/allowed']),
        )


def test_check_secure_field_paths_validates_immutable_config():
    """An immutable config view is traversed instead of being skipped as if nothing were configured."""
    config = make_immutable({'ssl': {'ca': '/etc/ssl/ca.pem'}})
    with pytest.raises(ValueError, match="ssl.ca.*not allowed from untrusted provider"):
        check_secure_field_paths(config, frozenset(['ssl.ca']), untrusted_security_config())


def auth_token_config(reader: dict[str, str], wrap: str) -> Any:
    token = {'reader': reader}
    if wrap == 'immutable':
        token = make_immutable(token)
    elif wrap == 'immutable_reader':
        token = {'reader': make_immutable(reader)}
    return {'rest_api_options': {'auth_token': token}}


AUTH_TOKEN_WRAPS = pytest.mark.parametrize('wrap', ['dict', 'immutable', 'immutable_reader'])


@AUTH_TOKEN_WRAPS
def test_check_secure_field_paths_blocks_nested_auth_token_file_reader(wrap):
    """A nested auth_token with a file reader is validated like a top-level auth_token, mutable or not."""
    config = auth_token_config({'type': 'file', 'path': '/var/secret'}, wrap)
    with pytest.raises(ValueError, match="rest_api_options.auth_token.*not allowed from untrusted provider"):
        check_secure_field_paths(config, frozenset(['rest_api_options.auth_token']), untrusted_security_config())


@AUTH_TOKEN_WRAPS
def test_check_secure_field_paths_allows_nested_auth_token_file_reader_via_allowlist(wrap):
    """A nested auth_token file reader whose path is allowlisted is allowed, mutable or not."""
    config = auth_token_config({'type': 'file', 'path': '/var/secret'}, wrap)
    check_secure_field_paths(
        config,
        frozenset(['rest_api_options.auth_token']),
        untrusted_security_config(file_paths_allowlist=['/var']),
    )


@AUTH_TOKEN_WRAPS
def test_check_secure_field_paths_allows_nested_auth_token_without_file_reader(wrap):
    """A nested auth_token with a non-file reader has no local path and is allowed, mutable or not."""
    config = auth_token_config({'type': 'oauth', 'url': 'https://example.com'}, wrap)
    check_secure_field_paths(config, frozenset(['rest_api_options.auth_token']), untrusted_security_config())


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


def test_nested_secure_field_path_blocked_from_untrusted_provider(dd_run_check):
    """Nested secure fields declared in SECURE_FIELD_PATHS are blocked end-to-end from untrusted providers."""
    instance = {'obj': {'foo': True, 'secret_path': '/etc/ssl/nested.pem'}}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    with pytest.raises(Exception, match="(?s)ConfigurationError.*obj.secret_path.*not allowed from untrusted provider"):
        dd_run_check(check)


def test_nested_secure_field_path_allowed_via_allowlist(dd_run_check):
    """Nested secure fields whose path is in the allowlist are allowed end-to-end."""
    instance = {'obj': {'foo': True, 'secret_path': '/etc/ssl/nested.pem'}}
    security_config = SecurityConfig(
        check_name='test', provider='kubernetes', ignore_untrusted_file_params=True, file_paths_allowlist=['/etc/ssl']
    )
    check = Check('test', {}, [instance], security_config=security_config)
    check.check_id = 'test:123'

    dd_run_check(check)

    assert check.config.obj.secret_path == '/etc/ssl/nested.pem'


def test_nested_secure_field_path_allowed_from_trusted_provider(dd_run_check, datadog_agent, monkeypatch):
    """The provider is resolved when the model loads, after the Agent assigns it, not at construction."""
    monkeypatch.setitem(datadog_agent._config, 'integration_ignore_untrusted_file_params', True)
    monkeypatch.setitem(datadog_agent._config, 'integration_trusted_providers', ['file'])
    instance = {'obj': {'foo': True, 'secret_path': '/etc/ssl/nested.pem'}}
    check = Check('test', {}, [instance])
    check.check_id = 'test:123'
    check.provider = 'file'

    dd_run_check(check)

    assert check.config.obj.secret_path == '/etc/ssl/nested.pem'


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


@pytest.mark.parametrize(
    'field, remapper',
    [
        pytest.param('auth_token', None, id='auth_token'),
        pytest.param('token', {'token': {'name': 'auth_token'}}, id='remapped from another field'),
    ],
)
def test_auth_token_file_reader_blocked_from_untrusted_provider_without_config_models(token_file, field, remapper):
    """The generic OpenMetrics check never loads config models, so auth_token must be gated before it is read.

    A rejection must hold for every later request on the same client, never falling back to reading the token.
    """
    instance = {field: auth_token_file_reader(token_file)}
    security_config = SecurityConfig(check_name='test', provider='kubernetes', ignore_untrusted_file_params=True)
    check = ModelLessCheck('test', {}, [instance], security_config=security_config)
    check.HTTP_CONFIG_REMAPPER = remapper
    http = check.create_http_client()

    for _ in range(2):
        with pytest.raises(ConfigurationError, match="auth_token.*not allowed from untrusted provider"):
            http.handle_auth_token(method='get', url='http://localhost', default_options=http.options)

    assert 'Authorization' not in http.options['headers']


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
