# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import call

import httpx
import pytest
from pydantic import TypeAdapter, ValidationError

from ddev.cli.release.branch.build_agent import ensure_build_agent_yaml_updated
from ddev.cli.release.branch.create import compute_next_milestone, update_release_json
from ddev.cli.validate.pr_description import _check_pr_description, _checklist
from ddev.utils.fs import Path
from ddev.utils.github_errors import GitHubAuthenticationError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from tests.helpers.github_async import FakeAsyncGitHubClient
    from tests.helpers.runner import CliRunner


def malformed_response_error() -> ValidationError:
    try:
        TypeAdapter(int).validate_python('not an int')
    except ValidationError as e:
        return e
    raise AssertionError('validation unexpectedly passed')


@pytest.mark.parametrize(
    'name',
    [
        pytest.param("7.5.2", id='does not end with ".x"'),
        pytest.param("7.5.6.x", id='too many parts'),
        pytest.param("7.x", id='not enough parts'),
    ],
)
def test_create_invalid_branch_name(ddev, name, mocker):
    # Mock the confirmation to bypass it (we're testing validation, not confirmation)
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', name)
    assert result.exit_code == 1, result.output
    assert f'Invalid branch name: {name}. Branch name must match the pattern ^\\d+\\.\\d+\\.x$\n' in result.output


@pytest.mark.parametrize(
    'yaml_updated',
    [
        pytest.param(True, id='build_agent_yaml_updated'),
        pytest.param(False, id='build_agent_yaml_unchanged'),
    ],
)
def test_create_branch(ddev, mocker, yaml_updated, fake_async_github):
    """Test that the full git workflow is executed correctly."""
    run_mock = mocker.patch('ddev.utils.git.GitRepository.run')
    label_mock = mocker.patch('ddev.utils.github.GitHubManager.create_label')
    milestone_mock = mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=yaml_updated)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '5.5.x')

    assert result.exit_code == 0, result.output

    # Release branch workflow
    run_mock.assert_any_call('checkout', 'master')
    run_mock.assert_any_call('pull', 'origin', 'master')
    run_mock.assert_any_call('checkout', '-B', '5.5.x')
    run_mock.assert_any_call('push', 'origin', '5.5.x')

    # yaml commit only happens when build_agent.yaml was updated
    yaml_commit = call('add', '.gitlab/build_agent.yaml')
    assert (yaml_commit in run_mock.call_args_list) is yaml_updated

    # GitHub API calls
    label_mock.assert_called_once_with('backport/5.5.x', '5319e7')
    milestone_mock.assert_called_once_with('5.6.0')
    pr = fake_async_github.last_call('create_pull_request').kwargs
    assert (pr['head'], pr['base']) == ('release/bump-milestone-5.6.0', 'master')

    # Milestone bump workflow
    run_mock.assert_any_call('fetch', 'origin', 'master')
    run_mock.assert_any_call('checkout', '-B', 'release/bump-milestone-5.6.0', 'origin/master')
    # Defensive restore prevents the build_agent.yaml change on the release branch
    # from leaking into the milestone-bump commit (see PR #23977 leak).
    run_mock.assert_any_call('checkout', 'origin/master', '--', '.gitlab/build_agent.yaml')
    run_mock.assert_any_call('add', 'release.json')
    run_mock.assert_any_call('commit', '-m', 'Update current_milestone to 5.6.0')
    run_mock.assert_any_call('push', 'origin', 'release/bump-milestone-5.6.0')

    # Verify repo is restored to master after milestone bump
    assert run_mock.call_args_list[-1] == call('checkout', 'master')


def test_ensure_build_agent_yaml_updated(mocker, tmp_path):
    build_agent_path = Path(tmp_path / '.gitlab' / 'build_agent.yaml')
    build_agent_path.parent.ensure_dir_exists()
    build_agent_path.write_text('.build-agent-tpl:\n  trigger:\n    branch: main\n')

    app_mock = mocker.MagicMock()
    mocker.patch('ddev.cli.release.branch.build_agent.agent_branch_exists', return_value=True)

    with Path(tmp_path).as_cwd():
        result = ensure_build_agent_yaml_updated(app_mock, '7.99.x')

    assert result is True
    assert 'branch: 7.99.x' in build_agent_path.read_text()
    app_mock.repo.git.capture.assert_not_called()


def test_ensure_build_agent_yaml_updated_ignores_unrelated_main_branch(mocker, tmp_path):
    build_agent_path = Path(tmp_path / '.gitlab' / 'build_agent.yaml')
    build_agent_path.parent.ensure_dir_exists()
    content = '.build-agent-tpl:\n  trigger:\n    branch: main\nunrelated-job:\n  trigger:\n    branch: main\n'
    build_agent_path.write_text(content)

    app_mock = mocker.MagicMock()
    mocker.patch('ddev.cli.release.branch.build_agent.agent_branch_exists', return_value=True)

    with Path(tmp_path).as_cwd():
        result = ensure_build_agent_yaml_updated(app_mock, '7.99.x')

    assert result is True
    assert build_agent_path.read_text() == (
        '.build-agent-tpl:\n  trigger:\n    branch: 7.99.x\nunrelated-job:\n  trigger:\n    branch: main\n'
    )
    app_mock.abort.assert_not_called()


def test_ensure_build_agent_yaml_updated_skips_when_agent_branch_missing(mocker, tmp_path):
    """Leave `main` in place when the matching DataDog/datadog-agent branch does not exist yet."""
    build_agent_path = Path(tmp_path / '.gitlab' / 'build_agent.yaml')
    build_agent_path.parent.ensure_dir_exists()
    original_content = '.build-agent-tpl:\n  trigger:\n    branch: main\n'
    build_agent_path.write_text(original_content)

    app_mock = mocker.MagicMock()
    mocker.patch('ddev.cli.release.branch.build_agent.agent_branch_exists', return_value=False)

    with Path(tmp_path).as_cwd():
        result = ensure_build_agent_yaml_updated(app_mock, '7.99.x')

    assert result is False
    assert build_agent_path.read_text() == original_content
    app_mock.display_warning.assert_called_once()
    warning_message = app_mock.display_warning.call_args[0][0]
    assert '7.99.x' in warning_message
    assert 'datadog-agent' in warning_message


def test_ensure_build_agent_yaml_updated_aborts_on_multiple_template_main_branches(mocker, tmp_path):
    build_agent_path = Path(tmp_path / '.gitlab' / 'build_agent.yaml')
    build_agent_path.parent.ensure_dir_exists()
    content = '.build-agent-tpl:\n  trigger:\n    branch: main\n    branch: main\n'
    build_agent_path.write_text(content)

    app_mock = mocker.MagicMock()
    app_mock.abort.side_effect = RuntimeError('abort')

    with Path(tmp_path).as_cwd(), pytest.raises(RuntimeError, match='abort'):
        ensure_build_agent_yaml_updated(app_mock, '7.99.x')

    assert build_agent_path.read_text() == content
    app_mock.abort.assert_called_once_with(
        'Expected exactly one `.build-agent-tpl` branch pointing to `main` in `.gitlab/build_agent.yaml`; found 2.'
    )


def test_ensure_build_agent_yaml_updated_already_on_release_branch(mocker, tmp_path):
    """Test early return when file already points to a release branch."""
    build_agent_path = Path(tmp_path / '.gitlab' / 'build_agent.yaml')
    build_agent_path.parent.ensure_dir_exists()
    build_agent_path.write_text(
        '.build-agent-tpl:\n  trigger:\n    branch: 7.98.x\nunrelated-job:\n  trigger:\n    branch: main\n'
    )

    app_mock = mocker.MagicMock()

    with Path(tmp_path).as_cwd():
        result = ensure_build_agent_yaml_updated(app_mock, '7.99.x')

    assert result is False
    assert 'branch: 7.98.x' in build_agent_path.read_text()
    assert 'branch: main' in build_agent_path.read_text()
    app_mock.repo.git.capture.assert_not_called()


def test_ensure_build_agent_yaml_updated_file_not_found(mocker, tmp_path):
    """Test graceful handling when build_agent.yaml does not exist."""
    app_mock = mocker.MagicMock()

    with Path(tmp_path).as_cwd():
        result = ensure_build_agent_yaml_updated(app_mock, '7.99.x')

    assert result is False
    app_mock.display_warning.assert_called_once()


def test_create_branch_confirmation_required(ddev, mocker, fake_async_github):
    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=False)

    result = ddev('release', 'branch', 'create', '5.5.x')

    assert result.exit_code == 1, result.output
    assert 'Did not get confirmation' in result.output


def test_create_branch_with_suggestion(ddev, mocker, fake_async_github):
    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.git.GitRepository.capture', return_value='  origin/7.77.x\n  origin/7.76.x\n')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.prompt', return_value='7.78.x')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create')

    assert result.exit_code == 0, result.output
    assert 'Creating the release branch `7.78.x`' in result.output


def test_create_branch_with_gap_suggests_missing_branch(ddev, mocker, fake_async_github):
    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.git.GitRepository.capture', return_value='  origin/7.62.x\n  origin/7.60.x\n')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.prompt', return_value='7.61.x')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create')

    assert result.exit_code == 0, result.output
    assert 'Gap detected' in result.output
    assert 'Creating the release branch `7.61.x`' in result.output


@pytest.mark.parametrize(
    'branch_name,expected_milestone',
    [
        pytest.param('7.79.x', '7.80.0', id='standard_minor_bump'),
        pytest.param('7.0.x', '7.1.0', id='zero_minor'),
        pytest.param('8.5.x', '8.6.0', id='different_major'),
        pytest.param('7.99.x', '7.100.0', id='large_minor_rollover'),
    ],
)
def test_compute_next_milestone(branch_name, expected_milestone):
    assert compute_next_milestone(branch_name) == expected_milestone


def test_update_release_json(tmp_path):
    release_json = Path(tmp_path / 'release.json')
    release_json.write_text('{\n\t"other_key": "value",\n\t"current_milestone": "7.79.0"\n}\n')

    update_release_json(release_json, '7.80.0')

    data = json.loads(release_json.read_text())
    assert data['current_milestone'] == '7.80.0'
    assert data['other_key'] == 'value'


def test_update_release_json_file_not_found(tmp_path):
    release_json = Path(tmp_path / 'release.json')
    assert not release_json.exists()

    update_release_json(release_json, '7.80.0')

    assert release_json.exists()
    data = json.loads(release_json.read_text())
    assert data == {'current_milestone': '7.80.0'}


def test_create_branch_creates_milestone_and_pr(ddev, mocker, fake_async_github):
    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '7.79.x')

    assert result.exit_code == 0, result.output
    assert 'Creating the `7.80.0` milestone' in result.output
    assert 'Updating release.json with new milestone `7.80.0`' in result.output
    assert 'Pull request created' in result.output
    assert 'Added `qa/skip-qa` to the pull request.' in result.output
    assert 'All done' in result.output
    fake_async_github.assert_called_once_with(
        'add_labels_to_issue',
        owner='DataDog',
        repo='integrations-core',
        issue_number=1,
        labels=['qa/skip-qa'],
        timeout=None,
    )


def test_create_branch_milestone_pr_body_has_template_checklist(ddev, mocker, fake_async_github):
    # The pr-description validation fails on bodies missing the template checklist (PR #25844).
    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '7.79.x')

    assert result.exit_code == 0, result.output
    body = fake_async_github.last_call('create_pull_request').kwargs['body']
    assert 'Updates `current_milestone` in `release.json` to `7.80.0`' in body
    assert '`7.79.x`' in body
    template = (Path(__file__).parents[5] / '.github' / 'PULL_REQUEST_TEMPLATE.md').read_text()
    required_items = list(_checklist(template))
    assert required_items
    # Every item is present but left unticked: only the human author may tick them.
    assert _check_pr_description(body, required_items) == [
        f'Unchecked checklist item: {item}' for item in required_items
    ]


def test_create_branch_milestone_already_exists(ddev, mocker, fake_async_github):
    from httpx import HTTPStatusError, Request, Response

    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone').side_effect = HTTPStatusError(
        'Validation Failed',
        request=Request('POST', 'https://api.github.com/repos/test/milestones'),
        response=Response(422),
    )
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '7.79.x')

    assert result.exit_code == 0, result.output
    assert 'already exists' in result.output
    assert 'Pull request created' in result.output
    assert 'All done' in result.output


def test_create_branch_milestone_server_error(ddev, mocker):
    from httpx import HTTPStatusError, Request, Response

    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone').side_effect = HTTPStatusError(
        'Internal Server Error',
        request=Request('POST', 'https://api.github.com/repos/test/milestones'),
        response=Response(500),
    )
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('click.confirm', return_value=True)

    with pytest.raises(HTTPStatusError):
        ddev('release', 'branch', 'create', '7.79.x')


def test_create_branch_push_failure(ddev, mocker, fake_async_github):
    def push_fails(*args):
        if args == ('push', 'origin', 'release/bump-milestone-7.80.0'):
            raise OSError('push failed')

    mocker.patch('ddev.utils.git.GitRepository.run', side_effect=push_fails)
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '7.79.x')

    assert result.exit_code == 0, result.output
    assert 'Milestone branch update failed' in result.output
    assert 'git push origin release/bump-milestone-7.80.0' in result.output
    fake_async_github.assert_not_called('create_pull_request')


def test_create_branch_pr_creation_failure(ddev, mocker, fake_async_github):
    from httpx import HTTPError

    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    fake_async_github.mock_response('create_pull_request', HTTPError('API error'))
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '7.79.x')

    assert result.exit_code == 0, result.output
    assert 'Failed to create the pull request' in result.output
    assert 'All done' in result.output


def test_create_branch_pr_authentication_failure_uses_central_handler(ddev, mocker, fake_async_github):
    request = httpx.Request('POST', 'https://api.github.com/repos/DataDog/integrations-core/pulls')
    response = httpx.Response(403, request=request)
    error = httpx.HTTPStatusError('forbidden', request=request, response=response)

    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    fake_async_github.mock_response('create_pull_request', GitHubAuthenticationError.from_http_status_error(error))
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '7.79.x')

    assert result.exit_code == 1, result.output
    assert 'ddev config set github.token' in result.output
    assert 'Please create one manually from `release/bump-milestone-7.80.0` to `master`' in result.output


def http_status_error() -> httpx.HTTPStatusError:
    request = httpx.Request('POST', 'https://api.github.com/repos/DataDog/integrations-core/issues/1/labels')
    return httpx.HTTPStatusError('forbidden', request=request, response=httpx.Response(403, request=request))


@pytest.mark.parametrize(
    'error',
    [
        pytest.param(httpx.HTTPError('API error'), id='http_error'),
        pytest.param(GitHubAuthenticationError.from_http_status_error(http_status_error()), id='authentication'),
        pytest.param(malformed_response_error(), id='malformed_response'),
        pytest.param(json.JSONDecodeError('Expecting value', '', 0), id='non_json_response'),
    ],
)
def test_create_branch_label_failure_keeps_the_created_pr(
    ddev: CliRunner, mocker: MockerFixture, fake_async_github: FakeAsyncGitHubClient, error: Exception
):
    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    fake_async_github.mock_response('add_labels_to_issue', error)
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '7.79.x')

    assert result.exit_code == 0, result.output
    assert 'Pull request created' in result.output
    assert 'Failed to create the pull request' not in result.output
    assert 'Please add the labels manually' in result.output
    assert 'Added `qa/skip-qa`' not in result.output
    assert 'All done' in result.output


@pytest.mark.parametrize(
    'error',
    [
        pytest.param(httpx.ReadTimeout('timed out'), id='read_timeout'),
        pytest.param(httpx.RemoteProtocolError('connection dropped'), id='dropped_connection'),
        pytest.param(malformed_response_error(), id='malformed_response'),
        pytest.param(json.JSONDecodeError('Expecting value', '', 0), id='non_json_response'),
    ],
)
def test_create_branch_unconfirmed_pr_asks_to_check_for_the_pr(
    ddev: CliRunner, mocker: MockerFixture, fake_async_github: FakeAsyncGitHubClient, error: Exception
):
    mocker.patch('ddev.utils.git.GitRepository.run')
    mocker.patch('ddev.utils.github.GitHubManager.create_label')
    mocker.patch('ddev.utils.github.GitHubManager.create_milestone')
    fake_async_github.mock_response('create_pull_request', error)
    mocker.patch('ddev.cli.release.branch.create.ensure_build_agent_yaml_updated', return_value=False)
    mocker.patch('ddev.cli.release.branch.create.update_release_json')
    mocker.patch('click.confirm', return_value=True)

    result = ddev('release', 'branch', 'create', '7.79.x')

    assert result.exit_code == 0, result.output
    assert 'Check whether a pull request from `release/bump-milestone-7.80.0` already exists' in result.output
    assert 'Failed to create the pull request' not in result.output
    assert 'errors.pydantic.dev' not in result.output
    fake_async_github.assert_not_called('add_labels_to_issue')
