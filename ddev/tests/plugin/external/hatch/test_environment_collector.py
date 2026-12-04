# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import shlex
import sys
from pathlib import Path, PurePosixPath

import pytest

from ddev.plugin.external.hatch.environment_collector import DatadogChecksEnvironmentCollector, shell_quote


def tokenize(command):
    """Tokenize a generated command the way a POSIX shell does (Hatch runs scripts with ``shell=True``)."""
    return shlex.split(command)


@pytest.fixture
def fake_checkout(tmp_path):
    """Build a fake in-core checkout, returning `(integrations_core, integration_root)`."""

    def _make(*extra_dirs, whitespace=False):
        base = tmp_path / 'Jane Doe' if whitespace else tmp_path
        integrations_core = base / 'integrations-core'
        (integrations_core / 'datadog_checks_base').mkdir(parents=True)
        for extra_dir in extra_dirs:
            (integrations_core / extra_dir).mkdir()
        integration_root = integrations_core / 'fake_integration'
        integration_root.mkdir()
        return integrations_core, integration_root

    return _make


@pytest.mark.parametrize(
    'features, version, local_path, expected',
    [
        pytest.param(['deps'], '', None, 'datadog-checks-base[deps]', id='pypi_with_deps'),
        pytest.param([], '', None, 'datadog-checks-base[deps]', id='pypi_empty_features_defaults_to_deps'),
        pytest.param(['deps', 'http'], '', None, 'datadog-checks-base[deps,http]', id='pypi_multi_features'),
        pytest.param(['deps'], '1.2.3', None, 'datadog-checks-base[deps]==1.2.3', id='pypi_with_version'),
        pytest.param(
            ['deps'],
            '',
            PurePosixPath('/repo') / 'integrations-core' / 'datadog_checks_base',
            f"{PurePosixPath('/repo') / 'integrations-core' / 'datadog_checks_base'}[deps]",
            id='local_path_with_deps',
        ),
        pytest.param(
            ['deps', 'http'],
            '',
            PurePosixPath('/repo') / 'integrations-core' / 'datadog_checks_base',
            f"{PurePosixPath('/repo') / 'integrations-core' / 'datadog_checks_base'}[deps,http]",
            id='local_path_multi_features',
        ),
    ],
)
def test_format_base_package(monkeypatch, features, version, local_path, expected):
    # Pin to a POSIX target: a native `Path` would render backslashes on a Windows host,
    # which `shlex.quote` treats as unsafe and wraps in quotes, breaking the raw string comparison.
    monkeypatch.setattr(sys, 'platform', 'linux')

    assert DatadogChecksEnvironmentCollector.format_base_package(features, version=version, local_path=local_path) == (
        expected
    )


@pytest.mark.parametrize('whitespace', [False, True], ids=['plain_checkout', 'whitespace_checkout'])
def test_base_package_install_command_uses_absolute_path_in_core(fake_checkout, monkeypatch, tmp_path, whitespace):
    monkeypatch.delenv('DDEV_TEST_BASE_PACKAGE_VERSION', raising=False)

    integrations_core, integration_root = fake_checkout(whitespace=whitespace)
    monkeypatch.chdir(tmp_path)

    collector = DatadogChecksEnvironmentCollector(integration_root, {})
    command = collector.base_package_install_command(features=None)

    assert tokenize(command)[-1] == f"{integrations_core / 'datadog_checks_base'}[deps]"


@pytest.mark.parametrize('whitespace', [False, True], ids=['plain_checkout', 'whitespace_checkout'])
def test_test_package_install_command_uses_absolute_path_in_core(fake_checkout, whitespace):
    integrations_core, integration_root = fake_checkout('datadog_checks_dev', whitespace=whitespace)

    collector = DatadogChecksEnvironmentCollector(integration_root, {})
    command = collector.test_package_install_command

    assert tokenize(command)[-1] == str(integrations_core / 'datadog_checks_dev')


@pytest.mark.parametrize(
    'has_local_ruff_config, expected_relative_to',
    [
        pytest.param(True, 'self', id='local_ruff_config_returns_integration_root'),
        pytest.param(False, 'parent', id='no_local_ruff_config_returns_repo_root'),
    ],
)
def test_ruff_settings_dir_uses_absolute_path(
    fake_checkout, monkeypatch, tmp_path, has_local_ruff_config, expected_relative_to
):
    integrations_core, integration_root = fake_checkout()

    pyproject = '[project]\nname = "fake"\n'
    if has_local_ruff_config:
        pyproject += '\n[tool.ruff]\nline-length = 120\n'
    (integration_root / 'pyproject.toml').write_text(pyproject)

    monkeypatch.chdir(tmp_path)

    collector = DatadogChecksEnvironmentCollector(integration_root, {})
    settings_dir = collector.ruff_settings_dir()

    expected = str(integration_root) if expected_relative_to == 'self' else str(integrations_core)
    assert settings_dir == expected
    assert settings_dir not in ('.', '..')


def test_format_base_package_quotes_local_path_with_whitespace():
    local_path = Path('/Users/Jane Doe/integrations-core/datadog_checks_base')

    token = DatadogChecksEnvironmentCollector.format_base_package(['deps'], local_path=local_path)
    command = DatadogChecksEnvironmentCollector.uv_install_command('-e', token)

    assert tokenize(command)[-1] == f'{local_path}[deps]'


@pytest.mark.parametrize(
    'platform, path, expected',
    [
        pytest.param('linux', '/Users/Jane Doe/integrations-core', "'/Users/Jane Doe/integrations-core'", id='linux'),
        pytest.param('darwin', '/Users/Jane Doe/integrations-core', "'/Users/Jane Doe/integrations-core'", id='macos'),
        pytest.param(
            'win32', r'C:\Users\Jane Doe\integrations-core', r'"C:\Users\Jane Doe\integrations-core"', id='win'
        ),
    ],
)
def test_shell_quote_matches_target_shell(monkeypatch, platform, path, expected):
    monkeypatch.setattr(sys, 'platform', platform)

    assert shell_quote(path) == expected


def test_shell_quote_windows_groups_whitespace_path_into_one_token(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'win32')
    path = r'C:\Users\Jane Doe\integrations-core\datadog_checks_base'

    quoted = shell_quote(path)

    # cmd.exe treats a double-quoted span as a single argument; the path is recovered intact, spaces and all.
    assert quoted == f'"{path}"'
    assert quoted[1:-1] == path


def test_format_base_package_double_quotes_local_path_on_windows(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'win32')
    local_path = Path('/Users/Jane Doe/integrations-core/datadog_checks_base')

    token = DatadogChecksEnvironmentCollector.format_base_package(['deps'], local_path=local_path)

    assert token == f'"{local_path}"[deps]'


@pytest.mark.parametrize(
    'package_name, expects_flag',
    [
        pytest.param(None, True, id='integration_uses_explicit_package_bases'),
        pytest.param('ddev', False, id='ddev_infers_its_own_package_bases'),
    ],
)
def test_explicit_package_bases_is_only_used_for_the_namespace_packaged_integrations(
    fake_checkout, package_name, expects_flag
):
    """ddev's `src` layout resolves its own module names; the flag would name every module `src.ddev.*`.

    A `from ddev...` import then resolves to nothing and `ignore_missing_imports` turns it into `Any`,
    so mypy reports success while checking nothing that crosses a module boundary.
    """
    integrations_core, integration_root = fake_checkout(*([package_name] if package_name else []))
    package_root = integrations_core / package_name if package_name else integration_root

    collector = DatadogChecksEnvironmentCollector(package_root, {'check-types': True, 'mypy-files': ['.']})
    [command] = collector.get_initial_config()['lint']['scripts']['typing']

    assert ('--explicit-package-bases' in tokenize(command)) is expects_flag


@pytest.mark.parametrize(
    'script_name, config_flag',
    [
        pytest.param('style', '--config', id='ruff_style'),
        pytest.param('fmt', '--config', id='ruff_fmt'),
        pytest.param('typing', '--config-file', id='mypy_typing'),
    ],
)
def test_lint_commands_survive_whitespace_checkout(fake_checkout, monkeypatch, tmp_path, script_name, config_flag):
    integrations_core, integration_root = fake_checkout(whitespace=True)
    monkeypatch.chdir(tmp_path)

    collector = DatadogChecksEnvironmentCollector(integration_root, {'check-types': True, 'mypy-files': ['.']})
    scripts = collector.get_initial_config()['lint']['scripts']

    for command in scripts[script_name]:
        tokens = tokenize(command)
        if config_flag == '--config-file':
            # mypy's config path is built with `Path.__truediv__`, which uses the native separator.
            config_path = str(integrations_core / 'pyproject.toml')
            assert f'--config-file={config_path}' in tokens
        else:
            # ruff's config path is always joined with `/`, regardless of platform.
            config_path = f'{integrations_core}/pyproject.toml'
            assert config_path == tokens[tokens.index('--config') + 1]


@pytest.mark.parametrize(
    'config, checker',
    [
        pytest.param({'check-types': True}, 'ty', id='ty_by_default'),
        pytest.param({'check-types': True, 'ty-files': ['datadog_checks']}, 'ty', id='ty_options'),
        pytest.param({'check-types': True, 'mypy-deps': ['types-requests']}, 'mypy', id='mypy_deps'),
        pytest.param({'check-types': True, 'mypy-args': ['--strict']}, 'mypy', id='mypy_args'),
    ],
)
def test_packages_configuring_mypy_keep_it(fake_checkout, config, checker):
    """Repositories that have not migrated yet still run the checker their `mypy-*` options were written for."""
    _, integration_root = fake_checkout()

    collector = DatadogChecksEnvironmentCollector(integration_root, config)
    [command] = collector.get_initial_config()['lint']['scripts']['typing']

    assert tokenize(command)[0] == checker


def test_ty_lint_env_installs_the_package_dependencies(fake_checkout):
    """ty resolves imports against the environment, so the lint env must inherit what the package installs.

    A detached env, or one whose own `dependencies` replace the inherited ones, leaves every import unresolved.
    """
    _, integration_root = fake_checkout()

    collector = DatadogChecksEnvironmentCollector(
        integration_root, {'check-types': True, 'ty-deps': ['types-requests']}
    )
    lint_env = collector.get_initial_config()['lint']

    assert 'detached' not in lint_env
    assert 'dependencies' not in lint_env
    assert 'types-requests' in lint_env['extra-dependencies']


def test_lint_env_pydantic_follows_agent_requirements(fake_checkout):
    integrations_core, integration_root = fake_checkout()
    (integrations_core / 'agent_requirements.in').write_text('ddtrace==1.0.0\npydantic==9.9.9\n')

    collector = DatadogChecksEnvironmentCollector(integration_root, {})
    dependencies = collector.get_initial_config()['lint']['dependencies']

    assert [dep for dep in dependencies if dep.startswith('pydantic')] == ['pydantic==9.9.9']


def test_lint_env_pydantic_stays_pinned_without_agent_requirements(fake_checkout):
    _, integration_root = fake_checkout()

    collector = DatadogChecksEnvironmentCollector(integration_root, {})
    dependencies = collector.get_initial_config()['lint']['dependencies']

    [pydantic] = [dep for dep in dependencies if dep.startswith('pydantic')]
    assert pydantic.startswith('pydantic==')
