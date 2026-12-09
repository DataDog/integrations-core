import os
import re
import shlex
import sys
from functools import cached_property
from pathlib import Path
from typing import Any

from hatch.env.collectors.plugin.interface import EnvironmentCollectorInterface

RUFF_REQUIREMENT = 'ruff==0.11.10'
# Pinned because ty minor releases may add new diagnostics.
TY_REQUIREMENT = 'ty==1.1.0'
TY_CONFIG = Path(__file__).with_name('ty.toml')


def shell_quote(token: str) -> str:
    """Quote a token for the shell Hatch runs commands through: cmd.exe on Windows, POSIX sh elsewhere."""
    # Mypy has special recognition for sys.platform, not os.name.
    if sys.platform == 'win32':
        return f'"{token}"'
    return shlex.quote(token)


class DatadogChecksEnvironmentCollector(EnvironmentCollectorInterface):
    PLUGIN_NAME = 'datadog-checks'

    @cached_property
    def in_core_repo(self):
        return (self.root.parent / 'datadog_checks_base').is_dir()

    @cached_property
    def is_base_package(self):
        return self.root.name == 'datadog_checks_base'

    @cached_property
    def is_test_package(self):
        return self.root.name == 'datadog_checks_dev'

    @cached_property
    def is_dev_package(self):
        return self.root.name == 'ddev'

    @cached_property
    def package_directory(self):
        name = self.root.name
        if name == 'ddev':
            return 'src/ddev'

        if name == 'datadog_checks_base':
            directory = 'base'
        elif name == 'datadog_checks_dev':
            directory = 'dev'
        elif name == 'datadog_checks_downloader':
            directory = 'downloader'
        else:
            directory = name.replace('-', '_')

        return f'datadog_checks/{directory}'

    @cached_property
    def check_types(self):
        return self.config.get('check-types', False)

    @cached_property
    def disable_linter(self):
        return self.config.get('disable-linter', False)

    @cached_property
    def disable_formatter(self):
        return self.config.get('disable-formatter', False)

    def on_config(self, name: str, on_true: Any, on_false: Any) -> Any:
        """Return `on_true` if the config option `name` is set to true, otherwise return `on_false`"""
        if self.config.get(name, False):
            return on_true
        return on_false

    @cached_property
    def uses_mypy(self):
        """Packages that set any `mypy-*` option keep mypy; every other package is checked with ty."""
        return any(option.startswith('mypy-') for option in self.config)

    @cached_property
    def ty_args(self):
        return self.config.get('ty-args', [])

    @cached_property
    def ty_files(self):
        return self.config.get('ty-files', ['.'])

    @cached_property
    def ty_deps(self):
        return self.config.get('ty-deps', [])

    @cached_property
    def mypy_args(self):
        # Excluded for ddev: its `src` layout infers module names correctly, unlike the namespace
        # packages the integrations use, and the flag would name every module `src.ddev.*`.
        base_args = [] if self.is_dev_package else ['--explicit-package-bases']
        return base_args + self.config.get('mypy-args', []) + ['--install-types', '--non-interactive']

    @cached_property
    def mypy_files(self):
        return self.config.get('mypy-files', ['.'])

    @cached_property
    def mypy_deps(self):
        return self.config.get('mypy-deps', []) + ['mypy']

    @cached_property
    def test_package_install_command(self):
        if not self.in_core_repo:
            return self.uv_install_command('datadog-checks-dev')
        elif not (self.is_test_package or self.is_dev_package):
            return self.uv_install_command('-e', shell_quote(str(self.root.parent / 'datadog_checks_dev')))

    def base_package_install_command(self, features):
        from ddev.testing.constants import TestEnvVars

        if base_package_version := os.environ.get(TestEnvVars.BASE_PACKAGE_VERSION):
            return self.uv_install_command(self.format_base_package(features, version=base_package_version))
        elif not self.in_core_repo:
            return self.uv_install_command(self.format_base_package(features))
        elif not (self.is_base_package or self.is_dev_package):
            return self.uv_install_command(
                '-e', self.format_base_package(features, local_path=self.root.parent / 'datadog_checks_base')
            )

    @staticmethod
    def format_base_package(features, version='', local_path=None):
        if not features:
            features = ['deps']

        base_package = shell_quote(str(local_path)) if local_path is not None else 'datadog-checks-base'
        formatted = f'{base_package}[{",".join(sorted(features))}]'
        if version:
            formatted += f'=={version}'

        return formatted

    @staticmethod
    def uv_install_command(*args):
        return f'uv pip install {" ".join(args)}'

    def finalize_config(self, config):
        for env_name, env_config in config.items():
            env_config.setdefault('installer', 'uv')

            if env_name == 'default':
                # Always add ddtrace as a dependency for the default environment
                # This ensures we have it available when running tests to emit CI visibility data
                # For those integrations that already have ddtrace as a dependency, either directly
                # or through datadog_checks_base, this will have no effect.
                self.inject_ddtrace_dependency(env_config)

            is_template_env = env_name == 'default'
            is_test_env = env_config.setdefault('test-env', is_template_env)
            is_e2e_env = env_config.setdefault('e2e-env', is_template_env)
            env_config.setdefault('benchmark-env', env_name == 'bench')
            env_config.setdefault('latest-env', env_name == 'latest')
            if not (is_test_env or is_e2e_env):
                continue

            if not (self.is_test_package or self.is_dev_package):
                env_config.setdefault('features', ['deps'])

            # uv-managed venvs do not seed pip. Some tests and integration
            # scripts shell out to `python -m pip install`, so include pip as
            # a dependency to keep that working.
            env_config.setdefault('dependencies', []).append('pip')

            base_package_features = env_config.get('base-package-features', self.config.get('base-package-features'))
            install_commands = []
            if install_command := self.base_package_install_command(base_package_features):
                install_commands.append(install_command)

            if self.test_package_install_command:
                install_commands.append(self.test_package_install_command)

            scripts = env_config.setdefault('scripts', {})
            scripts['_dd-install-packages'] = install_commands
            env_config.setdefault('post-install-commands', []).insert(0, '_dd-install-packages')

            scripts['_dd-test'] = ['pytest -vv --benchmark-skip {args:tests}']
            scripts['_dd-test-cov'] = [
                f'pytest -vv --benchmark-skip --cov {self.package_directory} --cov tests '
                f'--cov-config=../.coveragerc --cov-report= --cov-append {{args:tests}}',
            ]
            scripts['_dd-benchmark'] = ['pytest -vv --benchmark-only --benchmark-cprofile=tottime {args:tests}']

            # Set defaults that will be called but allow users to override while
            # retaining access to them for reuse
            scripts.setdefault('test', '_dd-test')
            scripts.setdefault('test-cov', '_dd-test-cov')
            scripts.setdefault('benchmark', '_dd-benchmark')

    def lint_command(self, options: str, settings_dir: str) -> str:
        config = shell_quote(f'{settings_dir}/pyproject.toml')
        return self.on_config(
            'disable-linter',
            "echo 'Linter is disabled for this environment'",
            f'ruff check {options} --config {config} .',
        )

    def formatter_command(self, options: str, settings_dir: str) -> str:
        config = shell_quote(f'{settings_dir}/pyproject.toml')
        return self.on_config(
            'disable-formatter',
            "echo 'Formatter is disabled for this environment'",
            f'ruff format {options} --config {config} .',
        )

    def inject_ddtrace_dependency(self, env_config):
        if requirement := self.agent_requirement('ddtrace'):
            env_config.setdefault('dependencies', []).append(requirement)

    def agent_requirement(self, name: str) -> str | None:
        """Return the pinned requirement for `name` from the core repo's `agent_requirements.in`, if any."""
        if not self.in_core_repo:
            return None

        agent_requirements = self.root.parent / 'agent_requirements.in'
        if not agent_requirements.exists():
            return None

        for line in agent_requirements.read_text().splitlines():
            if line.startswith(f'{name}=='):
                return line.strip()

        return None

    def ruff_settings_dir(self):
        # If the local pyproject.toml exists and has ruff configuration, use it
        local_pyproject = self.root / 'pyproject.toml'
        if local_pyproject.exists():
            pyproject_text = local_pyproject.read_text()
            if re.search(r'\[tool\.ruff\]', pyproject_text):
                return str(self.root)
        return str(self.root.parent)

    def get_initial_config(self):
        # Sourced from the maintained baseline rather than hardcoded so that
        # `ddev meta scripts update-python-config` carries the lint environment along with
        # everything else it rewrites. Without an explicit `python`, Hatch would inherit the
        # interpreter ddev itself runs under, making linting depend on how ddev was installed.
        from ddev.repo.constants import PYTHON_VERSION

        settings_dir = self.ruff_settings_dir()

        lint_env: dict[str, Any] = {
            'installer': 'uv',
            'python': PYTHON_VERSION,
            'scripts': {
                'style': [
                    self.formatter_command('--diff --check', settings_dir),
                    self.lint_command('', settings_dir),
                ],
                'style-unsafe': [
                    self.formatter_command('--diff --check', settings_dir),
                    self.lint_command('--diff --unsafe-fixes', settings_dir),
                ],
                'fmt': [
                    self.formatter_command('', settings_dir),
                    self.lint_command('--fix', settings_dir),
                ],
                'fmt-unsafe': [
                    self.formatter_command('', settings_dir),
                    self.lint_command('--fix --unsafe-fixes', settings_dir),
                ],
                'all': ['style'],
            },
        }
        config = {'lint': lint_env}

        if self.check_types and not self.uses_mypy:
            # Not detached, so the env inherits `default` and installs the package with the dependencies its tests
            # run with: ty resolves imports against their real types. `extra-dependencies` keeps the inherited ones.
            lint_env['extra-dependencies'] = [RUFF_REQUIREMENT, TY_REQUIREMENT, *self.ty_deps]
            ty_args = ' '.join([*self.ty_args, *self.ty_files])
            lint_env['scripts']['typing'] = [
                f'ty check --config-file {shell_quote(str(TY_CONFIG))} --python-version {PYTHON_VERSION} {ty_args}'
            ]
            lint_env['scripts']['all'].append('typing')
            return config

        lint_env['detached'] = True
        # We pin deps in order to make CI more stable/reliable.
        lint_env['dependencies'] = [
            RUFF_REQUIREMENT,
            # Follows the Agent's pin so mypy's pydantic plugin matches runtime. The fallback only
            # applies outside the core repo, where `agent_requirements.in` does not exist.
            self.agent_requirement('pydantic') or 'pydantic==2.13.4',
            # uv-managed venvs do not seed pip, but mypy's --install-types
            # shells out to `python -m pip install` for missing type stubs.
            'pip',
        ]

        if self.check_types:
            mypy_config = shell_quote(f'--config-file={self.root.parent / "pyproject.toml"}')
            mypy_args = ' '.join(self.mypy_args)
            mypy_files = ' '.join(self.mypy_files)
            lint_env['scripts']['typing'] = [f'mypy {mypy_config} {mypy_args} {mypy_files}'.rstrip()]
            lint_env['scripts']['all'].append('typing')
            lint_env['dependencies'].extend(self.mypy_deps)

        return config
