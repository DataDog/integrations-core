# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.helpers.api import write_file

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

    from ddev.config.file import ConfigFileWithOverrides
    from ddev.repo.core import Repository
    from tests.helpers.git import ClonedRepo
    from tests.helpers.runner import CliRunner


@pytest.mark.parametrize(
    'repo, name, expected',
    [
        ('fake_repo', 'datadognew', 1),
        ('fake_extras_repo', 'datadog_agent', 1),
        ('fake_marketplace_repo', 'DataDog_new', 1),
        ('fake_repo', 'datadog_agent', 0),
        ('fake_marketplace_repo', 'datadog_monitor_importer_by_orus_group', 0),
        ('fake_extras_repo', '1e', 0),
        ('fake_repo', 'go-metro', 0),
        ('fake_marketplace_repo', 'new_service', 0),
    ],
)
def test_integration_directory_name(
    request: pytest.FixtureRequest, ddev: CliRunner, repo: str, name: str, expected: int
):
    repository: Repository = request.getfixturevalue(repo)
    (repository.path / name).mkdir()

    result = ddev('validate', 'integration-style', 'ALL')

    assert result.exit_code == expected, result.output
    if expected:
        assert name in result.output
        assert "does not start with 'datadog'" in result.output


@pytest.mark.parametrize(
    'name', ['café_service', 'NewService', 'new.service', 'new service', '_service', 'service-', 'service~old']
)
def test_invalid_directory_outside_selection(fake_repo: Repository, ddev: CliRunner, name: str):
    (fake_repo.path / name).mkdir()

    result = ddev('validate', 'integration-style', 'dummy')

    assert result.exit_code == 1, result.output
    assert 'lowercase ASCII letters' in result.output


@pytest.mark.parametrize(
    'origin, here', [('integrations-core', True), ('renamed-fork', True), (None, True), ('renamed-fork', False)]
)
def test_integration_directory_name_in_fork(
    fake_repo: Repository,
    ddev: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    config_file: ConfigFileWithOverrides,
    origin: str | None,
    here: bool,
):
    if origin:
        write_file(
            fake_repo.path / '.git', 'config', f'[remote "origin"]\n    url = git@github.com:example/{origin}.git\n'
        )
    if origin != 'integrations-core':
        write_file(fake_repo.path, 'pyproject.toml', '[tool.ddev]\nrepo = "core"\n')
    (fake_repo.path / 'datadog_new').mkdir()
    if here:
        monkeypatch.chdir(fake_repo.path)
    else:
        config_file.model.repos['fork'] = str(fake_repo.path)
        config_file.model.repo = 'fork'
        config_file.save()

    flags = ['--here'] if here else []
    result = ddev(*flags, 'validate', 'integration-style', 'all')

    assert result.exit_code == 1, result.output
    assert 'datadog_new' in result.output


@pytest.mark.parametrize('selection', [(), ('Changed',), ('first_service', 'second_service')])
def test_python_style_selection(repository: ClonedRepo, ddev: CliRunner, selection: tuple[str, ...]):
    for name in ('first_service', 'second_service'):
        write_file(repository.path / name / 'datadog_checks' / name, 'check.py', 'def check(self, instance): pass')

    result = ddev('validate', 'integration-style', '-v', *selection)

    assert result.exit_code == 0, result.output
    assert 'first_service' in result.output
    assert 'second_service' in result.output
    assert 'Warnings: 2' in result.output


def test_name_errors_survive_failed_comparison(fake_repo: Repository, ddev: CliRunner, mocker: MockerFixture):
    (fake_repo.path / 'datadog_new').mkdir()
    mocker.patch('ddev.utils.git.GitRepository.changed_files', side_effect=OSError('missing origin/master'))

    result = ddev('validate', 'integration-style', '-v')

    assert result.exit_code == 1, result.output
    assert 'datadog_new' in result.output
    assert 'missing origin/master' in result.output


def test_missing_checkout(config_file: ConfigFileWithOverrides, ddev: CliRunner, tmp_path: Path):
    config_file.model.repos['core'] = str(tmp_path / 'missing')
    config_file.save()

    result = ddev('validate', 'integration-style', 'all')

    assert result.exit_code == 1, result.output
    assert 'Use --here' in result.output


@pytest.mark.parametrize('verbose', [True, False])
def test_check_instance_warning(fake_repo: Repository, ddev: CliRunner, verbose: bool):
    source = 'def check(self, instance): pass'
    write_file(fake_repo.path / 'dummy/datadog_checks/dummy', 'check.py', source)
    write_file(fake_repo.path / 'dummy/tests', 'test_check.py', source)
    write_file(fake_repo.path / 'dummy2/datadog_checks/dummy2', 'check.py', source)

    flags = ['-v'] if verbose else []
    result = ddev('validate', 'integration-style', 'dummy', *flags, env={'CI': 'true'})

    assert result.exit_code == 0, result.output
    annotations = [line for line in result.output.splitlines() if line.startswith('::warning file=')]
    if verbose:
        assert 'Warnings: 1' in result.output
        assert len(annotations) == 1
        assert 'check.py,line=1::' in annotations[0]
        assert 'self.instance' in annotations[0]
    else:
        assert 'self.instance' not in result.output
