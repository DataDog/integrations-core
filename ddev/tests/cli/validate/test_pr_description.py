# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
from datetime import timedelta

import httpx
import pytest

from ddev.cli.validate.pr_description import ENFORCED_SINCE, _check_pr_description, _checklist, _skip_reason
from ddev.utils.github_errors import GitHubAuthenticationError
from tests.helpers.github_async import make_github_user, make_pull_request

# Dates relative to the cutoff, so moving ENFORCED_SINCE doesn't break the tests.
OPENED_AFTER_CUTOFF = (ENFORCED_SINCE + timedelta(days=1)).isoformat()
OPENED_BEFORE_CUTOFF = (ENFORCED_SINCE - timedelta(seconds=1)).isoformat()

CHECKLIST_ITEMS = ['First required item', 'Second required item']
TEMPLATE = (
    '## Checklist before requesting review\n\n'
    '- [ ] First required item\n'
    '  <!-- How to verify: something. -->\n'
    '- [ ] Second required item\n\n'
    '## What does this PR do?\n'
)
VALID_BODY = '## Checklist before requesting review\n\n' + '\n'.join(f'- [x] {item}' for item in CHECKLIST_ITEMS)


def test_checklist_reads_template_items():
    assert _checklist(TEMPLATE) == {'First required item': False, 'Second required item': False}


def test_valid_body_has_no_errors():
    assert _check_pr_description(VALID_BODY, CHECKLIST_ITEMS) == []


def test_unticked_item_is_reported():
    body = VALID_BODY.replace('- [x] Second', '- [ ] Second')

    assert _check_pr_description(body, CHECKLIST_ITEMS) == ['Unchecked checklist item: Second required item']


@pytest.mark.parametrize(
    'body',
    [
        pytest.param('## Checklist before requesting review\n\n- [x] arbitrary', id='replaced'),
        pytest.param('', id='empty'),
    ],
)
def test_missing_items_are_reported(body):
    assert _check_pr_description(body, CHECKLIST_ITEMS) == [
        f'Missing checklist item (restore it from the template): {item}' for item in CHECKLIST_ITEMS
    ]


def test_item_hidden_in_html_comment_is_missing():
    body = VALID_BODY.replace('- [x] First required item', '<!--\n- [x] First required item\n-->')

    assert _check_pr_description(body, CHECKLIST_ITEMS) == [
        'Missing checklist item (restore it from the template): First required item'
    ]


def test_length_counts_visible_text_only():
    hidden = f'<!--{"hidden" * 1000}-->'
    at_limit = f'{VALID_BODY}\n' + 'x' * (3000 - len(VALID_BODY) - 1)

    assert _check_pr_description(at_limit + hidden, CHECKLIST_ITEMS) == []
    assert _check_pr_description(at_limit + 'x' + hidden, CHECKLIST_ITEMS) == [
        'PR description is 3001 characters; maximum is 3000. Trim the description before requesting review.'
    ]


@pytest.mark.parametrize(
    ('author', 'author_type', 'title', 'created_at', 'reason'),
    [
        pytest.param('human', 'User', 'Fix a bug', OPENED_AFTER_CUTOFF, None, id='human'),
        pytest.param('some-bot', 'User', 'Fix a bug', OPENED_AFTER_CUTOFF, None, id='bot-like-name-is-a-user'),
        pytest.param('dependabot[bot]', 'Bot', 'Bump x', OPENED_AFTER_CUTOFF, 'bot author dependabot[bot]', id='bot'),
        pytest.param('Copilot', 'Bot', 'Fix a bug', OPENED_AFTER_CUTOFF, 'bot author Copilot', id='copilot'),
        pytest.param('human', 'User', '[Release] Bumped x', OPENED_AFTER_CUTOFF, 'release PR', id='release'),
        pytest.param(
            'human',
            'User',
            'Fix a bug',
            OPENED_BEFORE_CUTOFF,
            f'PR opened before {ENFORCED_SINCE:%Y-%m-%d}',
            id='before-cutoff',
        ),
        pytest.param('human', 'User', 'Fix a bug', None, None, id='no-created-at'),
    ],
)
def test_skip_reason(author, author_type, title, created_at, reason):
    result = _skip_reason(author, author_type, title, created_at)

    if reason is None:
        assert result is None
    else:
        assert result is not None
        assert reason in result


@pytest.fixture
def pr_template(fake_repo):
    template_path = fake_repo.path / '.github' / 'PULL_REQUEST_TEMPLATE.md'
    template_path.write_text(TEMPLATE)
    return template_path


@pytest.fixture
def current_body(fake_async_github):
    """Serve the PR's current description from the fake GitHub client; defaults to a valid body."""

    def set_body(body: str | None) -> None:
        fake_async_github.mock_response('get_pull_request', make_pull_request(number=1234, body=body))

    set_body(VALID_BODY)
    return set_body


def _event_args(tmp_path, **overrides):
    pull_request = {
        'number': 1234,
        'base': {'repo': {'full_name': 'DataDog/integrations-core'}},
        **overrides,
    }
    event_path = tmp_path / 'event.json'
    event_path.write_text(json.dumps({'pull_request': pull_request}))
    return ['--event-name', 'pull_request', '--event-path', str(event_path)]


def test_cli_passes_with_ticked_checklist(ddev, tmp_path, pr_template, current_body, fake_async_github):
    result = ddev('validate', 'pr-description', *_event_args(tmp_path))

    assert result.exit_code == 0, result.output
    assert 'PR description check passed' in result.output
    assert fake_async_github.last_call('get_pull_request').kwargs == {
        'owner': 'DataDog',
        'repo': 'integrations-core',
        'pull_number': 1234,
        'timeout': None,
    }


@pytest.mark.parametrize('draft', [False, True], ids=['ready', 'draft'])
def test_cli_uses_live_pr_fields_over_event_snapshot(ddev, tmp_path, pr_template, fake_async_github, draft):
    body = VALID_BODY.replace('- [x] Second', '- [ ] Second') + '\n\n' + 'x' * 3000
    fake_async_github.mock_response('get_pull_request', make_pull_request(number=1234, body=body, draft=draft))
    args = _event_args(tmp_path, body=VALID_BODY, draft=not draft, title='[Release] Previous title')

    result = ddev('validate', 'pr-description', *args)

    if draft:
        assert result.exit_code == 0, result.output
        assert 'the checklist and length limit are enforced when marked ready for review' in result.output
    else:
        assert result.exit_code == 1, result.output
        assert 'Unchecked checklist item: Second required item' in result.output
        assert 'maximum is 3000' in result.output


def test_cli_fails_and_reports_errors(ddev, tmp_path, pr_template, current_body):
    current_body(None)

    result = ddev('validate', 'pr-description', *_event_args(tmp_path))

    assert result.exit_code == 1, result.output
    assert 'Missing checklist item (restore it from the template): First required item' in result.output


@pytest.mark.parametrize('draft', [False, True], ids=['ready-event', 'draft-event'])
def test_cli_requires_live_pr_data(ddev, tmp_path, pr_template, fake_async_github, draft):
    result = ddev('validate', 'pr-description', *_event_args(tmp_path, body=VALID_BODY, draft=draft))

    assert result.exit_code == 1, result.output
    assert 'Could not fetch the current pull request from GitHub. Rerun validation to try again.' in result.output


def test_cli_reports_authentication_error(ddev, tmp_path, pr_template, fake_async_github):
    request = httpx.Request('GET', 'https://api.github.com/repos/DataDog/integrations-core/pulls/1234')
    error = httpx.HTTPStatusError('Unauthorized', request=request, response=httpx.Response(401, request=request))
    fake_async_github.mock_response('get_pull_request', GitHubAuthenticationError.from_http_status_error(error))

    result = ddev('validate', 'pr-description', *_event_args(tmp_path))

    assert result.exit_code == 1, result.output
    assert 'GitHub denied the requested operation (HTTP 401)' in result.output


def test_cli_logs_live_pr_exemption(ddev, tmp_path, pr_template, fake_async_github):
    bot = make_github_user(login='renovate[bot]', type='Bot')
    fake_async_github.mock_response('get_pull_request', make_pull_request(number=1234, user=bot))

    result = ddev('validate', 'pr-description', *_event_args(tmp_path))

    assert result.exit_code == 0, result.output
    assert 'Skipping PR description check: bot author renovate[bot].' in result.output


@pytest.mark.parametrize(
    ('args', 'message'),
    [
        pytest.param(['--event-name', '', '--event-path', ''], 'Not running in a pull_request context', id='local'),
        pytest.param(
            ['--event-name', 'merge_group', '--event-path', ''],
            'Not running in a pull_request context',
            id='merge-group',
        ),
        pytest.param(
            ['--event-name', 'pull_request', '--event-path', ''], 'No GitHub event payload path given', id='no-path'
        ),
    ],
)
def test_cli_skips_outside_pull_request_events(ddev, args, message):
    result = ddev('validate', 'pr-description', *args)

    assert result.exit_code == 0, result.output
    assert message in result.output


@pytest.mark.parametrize('template', [None, '# Template without a checklist\n'], ids=['missing', 'no-checklist'])
def test_cli_skips_without_template_checklist(ddev, tmp_path, fake_repo, template):
    if template is not None:
        (fake_repo.path / '.github' / 'PULL_REQUEST_TEMPLATE.md').write_text(template)

    result = ddev('validate', 'pr-description', *_event_args(tmp_path))

    assert result.exit_code == 0, result.output
    assert 'no checklist items found' in result.output.lower()
