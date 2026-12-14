# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import base64
import email.parser
import hashlib
import os
import signal
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from twine.commands.check import check as twine_check

from ddev.release.placeholders import PlaceholderPorts, publish_placeholders
from ddev.repo.core import Repository
from ddev.utils.github_async.retry import SAFE_RETRY

GITHUB_TOKEN_URL = 'https://github-actions.example/token?api-version=2.0'
MINT_URL = 'https://pypi.org/_/oidc/mint-token'
UPLOAD_URL = 'https://upload.pypi.org/legacy/'
INSTALL_DOCS_URL = 'https://docs.datadoghq.com/agent/guide/integration-management/?tab=linux#install'
FAST_RETRY = SAFE_RETRY.replace(wait_initial=0.0, wait_max=0.0, wait_jitter=0.0)

REPO_PACKAGES = {
    'n8n': 'datadog-n8n',
    'kafka_consumer': 'datadog-kafka-consumer',
    'ddev': 'ddev',
    'datadog_checks_base': 'datadog-checks-base',
}


def _make_repo(tmp_path: Path) -> Repository:
    for name, package_name in REPO_PACKAGES.items():
        integration = tmp_path / name
        integration.mkdir()
        (integration / 'pyproject.toml').write_text(f'[project]\nname = "{package_name}"\n')
    (tmp_path / '.ddev').mkdir()
    (tmp_path / '.ddev' / 'config.toml').write_text(
        '[overrides.is-integration]\nddev = false\ndatadog_checks_base = false\n'
    )
    subprocess.run(['git', 'init', str(tmp_path)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True, capture_output=True)
    return Repository('local', str(tmp_path))


def _pypi_version(version: str | None) -> httpx.Response:
    """Answer a PyPI JSON query: None means the name is missing (404)."""
    if version is None:
        return httpx.Response(404)
    return httpx.Response(200, json={'info': {'version': version}})


def _parse_multipart(request: httpx.Request) -> tuple[dict[str, str], tuple[str, bytes]]:
    """Parse a multipart/form-data upload request into text fields and the uploaded file."""
    raw = b'Content-Type: ' + request.headers['content-type'].encode() + b'\r\n\r\n' + request.content
    message = email.parser.BytesParser().parsebytes(raw)
    fields: dict[str, str] = {}
    uploaded_file: tuple[str, bytes] | None = None
    for part in message.get_payload():
        name = part.get_param('name', header='content-disposition')
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if filename is not None:
            uploaded_file = (filename, payload)
        else:
            fields[name] = payload.decode()
    assert uploaded_file is not None
    return fields, uploaded_file


def _basic_auth_password(request: httpx.Request) -> str:
    scheme, encoded = request.headers['authorization'].split(' ', 1)
    assert scheme.lower() == 'basic'
    username, password = base64.b64decode(encoded).decode().split(':', 1)
    assert username == '__token__'
    return password


def _ports(handler: Callable[[httpx.Request], httpx.Response], **overrides) -> tuple[PlaceholderPorts, list[str]]:
    lines: list[str] = []
    ports = PlaceholderPorts(
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        notify=lambda level, text: lines.append(text),
        retry_policy=FAST_RETRY,
        **overrides,
    )
    return ports, lines


def _pypi_handler(
    states: dict[str, str | None] | None = None,
    *,
    queries: list[str] | None = None,
    uploads: list[httpx.Request] | None = None,
    upload_response: Callable[[httpx.Request], httpx.Response] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    states = states or {}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == UPLOAD_URL:
            if uploads is not None:
                uploads.append(request)
            if upload_response is not None:
                return upload_response(request)
            return httpx.Response(200)
        if url.startswith('https://pypi.org/pypi/'):
            if queries is not None:
                queries.append(url)
            name = url.rsplit('/', 2)[-2]
            return _pypi_version(states.get(name, '0.0.1'))
        raise AssertionError(f'Unexpected request: {request.method} {url}')

    return handler


def _failing_hatchling(stderr: bytes):
    """A build runner where every hatchling invocation fails; other commands run normally."""
    real_run = subprocess.run

    def run(command, **kwargs):
        if 'hatchling' not in command:
            return real_run(command, **kwargs)
        raise subprocess.CalledProcessError(1, command, stderr=stderr)

    return run


def test_dry_run_selects_names_still_at_the_empty_placeholder(tmp_path):
    ports, _ = _ports(_pypi_handler())

    report = publish_placeholders(_make_repo(tmp_path), ('n8n',), dry_run=True, ports=ports)

    assert report.selected == ['datadog-n8n']


def test_dry_run_skips_names_that_already_have_a_release(tmp_path):
    ports, lines = _ports(_pypi_handler({'datadog-n8n': '0.0.2'}))

    report = publish_placeholders(_make_repo(tmp_path), ('n8n',), dry_run=True, ports=ports)

    assert report.skipped == ['datadog-n8n']
    assert lines == ['Checking 1 names on PyPI...', '  skip datadog-n8n (already published)']


def test_resolves_every_name_spelling_once(tmp_path):
    queries: list[str] = []
    ports, _ = _ports(_pypi_handler(queries=queries))

    report = publish_placeholders(
        _make_repo(tmp_path), ('n8n', 'Datadog-N8N', 'kafka-consumer', 'datadog_tokumx'), dry_run=True, ports=ports
    )

    assert report.selected == ['datadog-kafka-consumer', 'datadog-n8n', 'datadog-tokumx']
    assert len(queries) == 3


def test_defaults_to_tracked_integrations_and_kept_names_excluding_untracked_dirs(tmp_path):
    repo = _make_repo(tmp_path)
    scratch = tmp_path / 'scratch_integration'
    scratch.mkdir()
    (scratch / 'pyproject.toml').write_text('[project]\nname = "datadog-scratch"\n')

    queries: list[str] = []
    ports, _ = _ports(_pypi_handler({'datadog-tokumx': None, 'datadog-kafka-consumer': '0.0.2'}, queries=queries))

    report = publish_placeholders(repo, dry_run=True, ports=ports)

    assert 'datadog-n8n' in report.selected
    assert 'datadog-tokumx' in report.selected
    assert 'datadog-datadog_checks_dependency_provider' in report.selected
    assert 'datadog-kafka-consumer' in report.skipped
    assert 'datadog-scratch' not in report.selected
    assert 'ddev' not in report.selected
    assert 'datadog-checks-base' not in report.selected
    assert len(queries) == 7


def test_publishes_a_built_placeholder_with_a_plain_token(tmp_path, monkeypatch):
    monkeypatch.setenv('DDEV_PYPI_TOKEN', 'pypi-xxx')
    uploads: list[httpx.Request] = []
    ports, lines = _ports(_pypi_handler(uploads=uploads))

    report = publish_placeholders(_make_repo(tmp_path), ('n8n',), ports=ports)

    assert report.published == {'datadog-n8n'}
    assert lines == ['Checking 1 names on PyPI...', '  ok datadog-n8n', 'Published 1, failed 0']
    (upload_request,) = uploads
    assert _basic_auth_password(upload_request) == 'pypi-xxx'
    fields, (wheel_name, wheel_bytes) = _parse_multipart(upload_request)
    assert fields[':action'] == 'file_upload'
    assert fields['protocol_version'] == '1'
    assert fields['name'] == 'datadog-n8n'
    assert fields['version'] == '0.0.2'
    assert fields['filetype'] == 'bdist_wheel'
    assert fields['pyversion'] == 'py2.py3'
    assert fields['description_content_type'] == 'text/markdown'
    assert INSTALL_DOCS_URL in fields['description']
    assert fields['sha256_digest'] == hashlib.sha256(wheel_bytes).hexdigest()

    wheel_path = tmp_path / wheel_name
    wheel_path.write_bytes(wheel_bytes)
    assert wheel_name.startswith('datadog_n8n-0.0.2-')
    assert not twine_check([str(wheel_path)])
    with zipfile.ZipFile(wheel_path) as archive:
        names = set(archive.namelist())
        (metadata_name,) = [name for name in names if name.endswith('METADATA')]
        metadata = archive.read(metadata_name).decode()
    assert 'datadog_n8n/__init__.py' in names
    assert INSTALL_DOCS_URL in metadata


def test_publishes_through_trusted_publishing_minting_one_token_per_package(tmp_path, monkeypatch):
    monkeypatch.delenv('DDEV_PYPI_TOKEN', raising=False)
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_URL', GITHUB_TOKEN_URL)
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'gh-secret')
    token_requests: list[httpx.Request] = []
    mint_requests: list[httpx.Request] = []
    uploads: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == 'github-actions.example':
            token_requests.append(request)
            return httpx.Response(200, json={'value': 'oidc-jwt'})
        if str(request.url) == MINT_URL:
            mint_requests.append(request)
            return httpx.Response(200, json={'token': 'pypi-minted'})
        if str(request.url) == UPLOAD_URL:
            uploads.append(request)
            return httpx.Response(200)
        return _pypi_version('0.0.1')

    ports, _ = _ports(handler)

    report = publish_placeholders(_make_repo(tmp_path), ('n8n', 'datadog-tokumx'), ports=ports)

    assert report.published == {'datadog-n8n', 'datadog-tokumx'}
    assert len(token_requests) == 2
    assert token_requests[0].headers['authorization'] == 'bearer gh-secret'
    assert dict(token_requests[0].url.params) == {'api-version': '2.0', 'audience': 'pypi'}
    assert len(mint_requests) == 2
    assert [_basic_auth_password(req) for req in uploads] == ['pypi-minted', 'pypi-minted']


def test_a_refused_mint_fails_only_its_own_package(tmp_path, monkeypatch):
    monkeypatch.delenv('DDEV_PYPI_TOKEN', raising=False)
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_URL', GITHUB_TOKEN_URL)
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'gh-secret')
    mint_responses = [
        httpx.Response(200, json={'token': 'pypi-minted'}),
        httpx.Response(400, text='invalid-publisher'),
    ]
    uploads: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == 'github-actions.example':
            return httpx.Response(200, json={'value': 'oidc-jwt'})
        if str(request.url) == MINT_URL:
            return mint_responses.pop(0)
        if str(request.url) == UPLOAD_URL:
            uploads.append(request)
            return httpx.Response(200)
        return _pypi_version('0.0.1')

    ports, lines = _ports(handler)

    report = publish_placeholders(_make_repo(tmp_path), ('n8n', 'datadog-tokumx'), ports=ports)

    assert len(report.published) == 1
    assert len(report.failed) == 1
    assert 'PyPI refused to mint an upload token for this workflow: invalid-publisher' in '\n'.join(lines)
    assert len(uploads) == 1


def test_retries_transient_pypi_check_mint_and_upload_failures(tmp_path, monkeypatch):
    monkeypatch.delenv('DDEV_PYPI_TOKEN', raising=False)
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_URL', GITHUB_TOKEN_URL)
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'gh-secret')
    check_attempts = 0
    github_tokens_issued = 0
    mint_jwts: list[str] = []
    upload_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal check_attempts, github_tokens_issued, upload_attempts
        if request.url.host == 'github-actions.example':
            github_tokens_issued += 1
            return httpx.Response(200, json={'value': f'oidc-jwt-{github_tokens_issued}'})
        if str(request.url) == MINT_URL:
            mint_jwts.append(request.content.decode())
            if len(mint_jwts) == 1:
                return httpx.Response(503, text='service unavailable')
            return httpx.Response(200, json={'token': 'pypi-minted'})
        if str(request.url) == UPLOAD_URL:
            upload_attempts += 1
            if upload_attempts == 1:
                raise httpx.ConnectError('transient reset')
            return httpx.Response(200)
        check_attempts += 1
        if check_attempts == 1:
            return httpx.Response(502)
        return _pypi_version('0.0.1')

    ports, _ = _ports(handler)

    report = publish_placeholders(_make_repo(tmp_path), ('n8n',), ports=ports)

    assert report.published == {'datadog-n8n'}
    assert check_attempts == 2
    assert github_tokens_issued == 2
    assert len(set(mint_jwts)) == 2
    assert upload_attempts == 2


def test_upload_reports_already_existing_file_as_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv('DDEV_PYPI_TOKEN', 'pypi-xxx')
    ports, lines = _ports(_pypi_handler(upload_response=lambda _: httpx.Response(400, text='File already exists.')))

    report = publish_placeholders(_make_repo(tmp_path), ('n8n',), ports=ports)

    assert report.published == set()
    assert report.failed == {}
    assert report.skipped == ['datadog-n8n']
    assert '  skip datadog-n8n (already exists on PyPI)' in lines


def test_a_failed_build_reports_the_hatchling_output(tmp_path, monkeypatch):
    monkeypatch.setenv('DDEV_PYPI_TOKEN', 'pypi-xxx')
    ports, lines = _ports(_pypi_handler(), run=_failing_hatchling(b'invalid metadata'))

    report = publish_placeholders(_make_repo(tmp_path), ('n8n',), ports=ports)

    assert list(report.failed) == ['datadog-n8n']
    assert '  FAIL datadog-n8n: hatchling build failed for datadog-n8n: invalid metadata' in lines


def test_prompts_for_a_token_in_a_terminal(tmp_path, monkeypatch):
    monkeypatch.delenv('DDEV_PYPI_TOKEN', raising=False)
    prompts = []
    uploads: list[httpx.Request] = []

    def prompt(text, hide_input):
        prompts.append((text, hide_input))
        return 'pypi-yyy'

    ports, _ = _ports(_pypi_handler(uploads=uploads), interactive=lambda: True, prompt=prompt)

    publish_placeholders(_make_repo(tmp_path), ('n8n',), ports=ports)

    assert prompts == [('PyPI API token: ', True)]
    assert [_basic_auth_password(req) for req in uploads] == ['pypi-yyy']


def test_the_environment_token_wins_over_the_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv('DDEV_PYPI_TOKEN', 'pypi-xxx')
    uploads: list[httpx.Request] = []
    ports, _ = _ports(
        _pypi_handler(uploads=uploads),
        interactive=lambda: True,
        prompt=lambda text, hide_input: pytest.fail('should not prompt'),
    )

    publish_placeholders(_make_repo(tmp_path), ('n8n',), ports=ports)

    assert [_basic_auth_password(req) for req in uploads] == ['pypi-xxx']


def test_command_aborts_on_unknown_names(ddev):
    result = ddev('release', 'placeholders', 'not-an-integration')

    assert result.exit_code == 1
    assert 'Unknown integration or package name: not-an-integration' in result.output


def test_command_aborts_without_a_token_or_trusted_publishing(ddev, monkeypatch):
    monkeypatch.delenv('DDEV_PYPI_TOKEN', raising=False)
    monkeypatch.delenv('ACTIONS_ID_TOKEN_REQUEST_URL', raising=False)
    monkeypatch.delenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', raising=False)

    result = ddev('--no-interactive', 'release', 'placeholders', 'n8n')

    assert result.exit_code == 1
    assert 'No PyPI API token available' in result.output


def _patch_async_client(mocker, handler: Callable[[httpx.Request], httpx.Response]) -> None:
    real_client = httpx.AsyncClient
    mocker.patch(
        'httpx.AsyncClient',
        side_effect=lambda: real_client(transport=httpx.MockTransport(handler)),
    )


def test_command_lists_selected_names_on_dry_run(ddev, mocker):
    _patch_async_client(mocker, _pypi_handler())

    result = ddev('release', 'placeholders', 'n8n', '--dry-run')

    assert result.exit_code == 0
    assert 'datadog-n8n' in result.stdout
    assert 'Nothing to publish.' not in result.output


def test_command_reports_nothing_to_publish(ddev, mocker):
    _patch_async_client(mocker, _pypi_handler({'datadog-n8n': '0.0.2'}))

    result = ddev('release', 'placeholders', 'n8n', '--dry-run')

    assert result.exit_code == 0
    assert 'Nothing to publish.' in result.output


def test_command_fails_when_the_pypi_check_errors(ddev, mocker):
    def failing_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError('connection refused')

    mocker.patch('ddev.release.placeholders.SAFE_RETRY', FAST_RETRY)
    _patch_async_client(mocker, failing_handler)

    result = ddev('--no-interactive', 'release', 'placeholders', 'n8n', '--dry-run')

    assert result.exit_code == 1
    assert 'FAIL datadog-n8n' in result.output
    assert 'Nothing to publish.' not in result.output


@pytest.mark.skipif(sys.platform == 'win32', reason='sends SIGINT to the process')
def test_a_stopped_run_fails_rather_than_reporting_success(tmp_path, monkeypatch):
    monkeypatch.setenv('DDEV_PYPI_TOKEN', 'pypi-xxx')

    def upload_interrupt(_: httpx.Request) -> httpx.Response:
        os.kill(os.getpid(), signal.SIGINT)
        return httpx.Response(200)

    ports, _ = _ports(_pypi_handler(upload_response=upload_interrupt))

    with pytest.raises(ValueError, match='Publishing placeholders stopped: cancelled'):
        publish_placeholders(_make_repo(tmp_path), ('n8n',), ports=ports)
