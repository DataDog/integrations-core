# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import io
import tarfile
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING

import httpx
import pytest

from ddev.cli.validate import licenses_utils
from ddev.cli.validate.licenses import (
    DOWNLOAD_RETRIES,
    GITHUB_PROBE_RETRIES,
    probe_github,
    scrape_copyright_data,
)
from ddev.utils.fs import Path
from ddev.utils.github import GitHubManager
from ddev.utils.toml import dump_toml_data, load_toml_file

if TYPE_CHECKING:
    from unittest.mock import MagicMock

# The mock transport rejects any request without an installed handler, so the early-error
# and extras-skip cases are covered against accidental network access too.
pytestmark = pytest.mark.usefixtures('mock_http')

PACKAGE_NAME = 'fake-package'
PACKAGE_VERSION = '1.2.3'
TARBALL_URL = f'https://files.pythonhosted.org/packages/{PACKAGE_NAME}-{PACKAGE_VERSION}.tar.gz'
PYPI_URL = f'https://pypi.org/pypi/{PACKAGE_NAME}/{PACKAGE_VERSION}/json'
SPDX_URL = 'https://raw.githubusercontent.com/spdx/license-list-data/v3.13/json/licenses.json'
GITHUB_REPO_URL = 'https://github.com/example-org/fake-package'
GITHUB_API_URL = 'https://api.github.com/repos/example-org/fake-package'
COPYRIGHT = 'Copyright (c) 2020 Fake Author'
EXPECTED_CSV = """Component,Origin,License,Copyright
fake-package,PyPI,MIT,Copyright (c) 2020 Fake Author
"""


def build_tar_gz(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def archive_bytes() -> bytes:
    return build_tar_gz({f'{PACKAGE_NAME}-{PACKAGE_VERSION}/LICENSE': f'# {COPYRIGHT}\n'.encode()})


def tarball_response() -> httpx.Response:
    return httpx.Response(200, content=archive_bytes())


class InterruptedStream(httpx.SyncByteStream):
    """Yields part of a response body, then raises like an interrupted download."""

    def __init__(self, error: httpx.ReadError | httpx.ReadTimeout | httpx.RemoteProtocolError) -> None:
        self.error = error

    def __iter__(self) -> Iterator[bytes]:
        yield archive_bytes()[:64]
        raise self.error


def interrupted_response(error: httpx.ReadError | httpx.ReadTimeout | httpx.RemoteProtocolError) -> httpx.Response:
    return httpx.Response(200, stream=InterruptedStream(error))


def pypi_response(*, author: str = '', home_page: str = '') -> httpx.Response:
    return httpx.Response(
        200,
        json={
            'info': {
                'name': PACKAGE_NAME,
                'version': PACKAGE_VERSION,
                'author': author,
                'maintainer': '',
                'author_email': '',
                'maintainer_email': '',
                'home_page': home_page,
                'license': '',
                'license_expression': 'MIT',
                'classifiers': [],
            },
            'urls': [{'url': TARBALL_URL}],
        },
    )


def github_repo_response(created_at: str = '2013-08-07T18:25:15Z') -> httpx.Response:
    return httpx.Response(200, json={'created_at': created_at})


class ProbeApp(dict):
    def __init__(self, github: GitHubManager):
        super().__init__()
        self.github = github


@pytest.fixture
def probe_app(fake_repo, terminal) -> Iterator[ProbeApp]:
    github = GitHubManager(fake_repo, user='', token='', status=terminal.status)
    try:
        yield ProbeApp(github)
    finally:
        github.client.close()


def spdx_response() -> httpx.Response:
    return httpx.Response(200, json={'licenses': [{'licenseId': 'Apache-2.0'}, {'licenseId': 'MIT'}]})


def install_license_handlers(mock_http: MagicMock) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == PYPI_URL:
            return pypi_response()
        elif url == SPDX_URL:
            return spdx_response()
        elif url == TARBALL_URL:
            return tarball_response()
        raise AssertionError(f'Unexpected HTTP request in test: {url}')

    mock_http.side_effect = respond


def write_requirements(repo_path: Path, *lines: str) -> None:
    path = repo_path / 'agent_requirements.in'
    path.write_text(''.join(lines) or f'{PACKAGE_NAME}=={PACKAGE_VERSION}\n', encoding='utf-8')


@pytest.mark.parametrize(
    'name, contents, expected_error_output',
    [
        pytest.param(
            'licenses',
            {'dummy_package': 'dummy_license'},
            'EXPLICIT_LICENSES contains additional package not in agent',
            id='explicit licenses',
        ),
        pytest.param(
            'repo',
            {'dummy_package': 'https://github.com/dummy_package'},
            'PACKAGE_REPO_OVERRIDES contains additional package not in agent',
            id='package repo overrides',
        ),
    ],
)
def test_error_extra_dependency(name, contents, expected_error_output, ddev, fake_repo, helpers):
    write_requirements(fake_repo.path)

    ddev_config_path = fake_repo.path / '.ddev' / 'config.toml'

    data = load_toml_file(ddev_config_path)

    data['overrides']['dependencies'] = {name: contents}

    dump_toml_data(data, ddev_config_path)

    result = ddev('validate', 'licenses')

    assert result.exit_code == 1, result.output

    # Check if expected error validation error message is in output
    assert expected_error_output in helpers.remove_trailing_spaces(result.output)


@pytest.mark.parametrize(
    'repo_fixture, expected_exit_code, expected_message',
    [
        pytest.param('fake_repo', 0, 'Passed: 1', id='Core integrations'),
        pytest.param(
            'fake_extras_repo',
            1,
            'License validation is only available for repo `core`, skipping for repo `extras`',
            id='Extras integrations',
        ),
    ],
)
def test_validate_repo(
    repo_fixture, expected_exit_code, expected_message, ddev, helpers, config_file, monkeypatch, mock_http, request
):
    repo = request.getfixturevalue(repo_fixture)

    if repo.name == 'core':
        write_requirements(repo.path)
        (repo.path / 'LICENSE-3rdparty.csv').write_text(EXPECTED_CSV, encoding='utf-8')
        # Replace the production extras with a controlled empty set so the expected CSV
        # only depends on this test's fixture data.
        monkeypatch.setattr(licenses_utils, 'ADDITIONAL_LICENSES', set())
        install_license_handlers(mock_http)

    result = ddev('validate', 'licenses')

    assert result.exit_code == expected_exit_code, result.output
    assert expected_message in helpers.remove_trailing_spaces(result.output)


def test_error_no_requirements_file(fake_repo, ddev, helpers):
    result = ddev('validate', 'licenses')

    assert result.exit_code == 1

    expected_error_output = 'Requirements file is not found. Out of sync, run'
    assert expected_error_output in helpers.remove_trailing_spaces(result.output)


def test_invalid_requirement(fake_repo, ddev, helpers):
    write_requirements(fake_repo.path, "aerospike==^4.0.0; sys_platform != 'win32' and sys_platform != 'darwin'\n")

    result = ddev('validate', 'licenses')

    assert result.exit_code == 1

    expected_error_output = 'InvalidRequirement error'
    assert expected_error_output in helpers.remove_trailing_spaces(result.output)
    assert 'aerospike==^4.0.0' in helpers.remove_trailing_spaces(result.output)


@pytest.mark.parametrize(
    'error',
    [
        pytest.param(httpx.ConnectError('[WinError 10054] connection reset'), id='connect error'),
        pytest.param(httpx.ConnectTimeout('connection timed out'), id='connect timeout'),
    ],
)
def test_scrape_recovers_from_transient_connection_failure(
    monkeypatch: pytest.MonkeyPatch, mock_http: MagicMock, error: httpx.ConnectError | httpx.ConnectTimeout
):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', TARBALL_URL)
        attempts.append(request)
        if len(attempts) == 1:
            raise error
        return tarball_response()

    mock_http.side_effect = respond
    monkeypatch.setattr(time, 'sleep', lambda _: None)

    assert scrape_copyright_data(TARBALL_URL) == COPYRIGHT
    assert len(attempts) == 2


def test_scrape_persistent_connection_failure_raises(monkeypatch: pytest.MonkeyPatch, mock_http: MagicMock):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', TARBALL_URL)
        attempts.append(request)
        assert len(attempts) <= DOWNLOAD_RETRIES + 1, f'unbounded retries: {len(attempts)} attempts'
        raise httpx.ConnectError('[WinError 10054] connection reset')

    mock_http.side_effect = respond
    monkeypatch.setattr(time, 'sleep', lambda _: None)

    with pytest.raises(httpx.ConnectError):
        scrape_copyright_data(TARBALL_URL)

    assert len(attempts) == DOWNLOAD_RETRIES + 1


@pytest.mark.parametrize(
    'error',
    [
        pytest.param(httpx.ReadError('read error'), id='read error'),
        pytest.param(httpx.ReadTimeout('read timed out'), id='read timeout'),
        pytest.param(
            httpx.RemoteProtocolError('peer closed connection without sending complete message body'),
            id='remote protocol error',
        ),
    ],
)
def test_scrape_recovers_from_interruption_during_response(
    monkeypatch: pytest.MonkeyPatch,
    mock_http: MagicMock,
    error: httpx.ReadError | httpx.ReadTimeout | httpx.RemoteProtocolError,
):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', TARBALL_URL)
        attempts.append(request)
        if len(attempts) == 1:
            return interrupted_response(error)
        return tarball_response()

    mock_http.side_effect = respond
    monkeypatch.setattr(time, 'sleep', lambda _: None)

    assert scrape_copyright_data(TARBALL_URL) == COPYRIGHT
    assert len(attempts) == 2


def test_scrape_persistent_interruption_during_response_raises(monkeypatch: pytest.MonkeyPatch, mock_http: MagicMock):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', TARBALL_URL)
        attempts.append(request)
        assert len(attempts) <= DOWNLOAD_RETRIES + 1, f'unbounded retries: {len(attempts)} attempts'
        return interrupted_response(httpx.ReadError('read error'))

    mock_http.side_effect = respond
    monkeypatch.setattr(time, 'sleep', lambda _: None)

    with pytest.raises(httpx.ReadError):
        scrape_copyright_data(TARBALL_URL)

    assert len(attempts) == DOWNLOAD_RETRIES + 1


def test_scrape_http_status_error_is_actionable(mock_http: MagicMock):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', TARBALL_URL)
        attempts.append(request)
        return httpx.Response(404, text='Not Found')

    mock_http.side_effect = respond

    with pytest.raises(httpx.HTTPStatusError):
        scrape_copyright_data(TARBALL_URL)

    assert len(attempts) == 1


@pytest.mark.parametrize(
    'failure',
    [
        pytest.param(httpx.Response(500, text='Internal Server Error'), id='http 500'),
        pytest.param(httpx.Response(502, text='Bad Gateway'), id='http 502'),
        pytest.param(httpx.Response(503, text='Service Unavailable'), id='http 503'),
        pytest.param(httpx.Response(504, text='Gateway Timeout'), id='http 504'),
        pytest.param(httpx.ConnectTimeout('connection timed out'), id='connect timeout'),
        pytest.param(httpx.ReadTimeout('read timed out'), id='read timeout'),
    ],
)
def test_probe_github_recovers_from_transient_failure(
    monkeypatch: pytest.MonkeyPatch,
    mock_http: MagicMock,
    probe_app,
    failure: httpx.Response | httpx.TransportError,
):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', GITHUB_API_URL)
        attempts.append(request)
        if len(attempts) == 1:
            if isinstance(failure, Exception):
                raise failure
            return failure
        return github_repo_response('2013-08-07T18:25:15Z')

    mock_http.side_effect = respond
    monkeypatch.setattr(time, 'sleep', lambda _: None)

    assert probe_github(GITHUB_REPO_URL, probe_app) == '2013 '
    assert len(attempts) == 2


@pytest.mark.parametrize(
    'failure, expected_exception',
    [
        pytest.param(httpx.Response(503, text='Service Unavailable'), httpx.HTTPStatusError, id='http 503'),
        pytest.param(httpx.ReadTimeout('read timed out'), httpx.ReadTimeout, id='read timeout'),
    ],
)
def test_probe_github_persistent_transient_failure_raises(
    monkeypatch: pytest.MonkeyPatch,
    mock_http: MagicMock,
    probe_app,
    failure: httpx.Response | httpx.TransportError,
    expected_exception: type[Exception],
):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', GITHUB_API_URL)
        attempts.append(request)
        assert len(attempts) <= GITHUB_PROBE_RETRIES + 1, f'unbounded retries: {len(attempts)} attempts'
        if isinstance(failure, Exception):
            raise failure
        return failure

    mock_http.side_effect = respond
    monkeypatch.setattr(time, 'sleep', lambda _: None)

    with pytest.raises(expected_exception):
        probe_github(GITHUB_REPO_URL, probe_app)

    assert len(attempts) == GITHUB_PROBE_RETRIES + 1


def test_probe_github_missing_repo_returns_empty_without_retry(mock_http: MagicMock, probe_app):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', GITHUB_API_URL)
        attempts.append(request)
        return httpx.Response(404, text='Not Found')

    mock_http.side_effect = respond

    assert probe_github(GITHUB_REPO_URL, probe_app) == ''
    assert len(attempts) == 1


def test_probe_github_non_retryable_status_raises_without_retry(mock_http: MagicMock, probe_app):
    attempts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert (request.method, str(request.url)) == ('GET', GITHUB_API_URL)
        attempts.append(request)
        return httpx.Response(403, text='API rate limit exceeded')

    mock_http.side_effect = respond

    with pytest.raises(httpx.HTTPStatusError):
        probe_github(GITHUB_REPO_URL, probe_app)

    assert len(attempts) == 1


@pytest.mark.parametrize(
    'archive_files, expected_copyright, expected_github_calls',
    [
        pytest.param(
            {f'{PACKAGE_NAME}-{PACKAGE_VERSION}/LICENSE': f'# {COPYRIGHT}\n'.encode()},
            COPYRIGHT,
            0,
            id='archive has copyright',
        ),
        pytest.param(
            {f'{PACKAGE_NAME}-{PACKAGE_VERSION}/LICENSE': b'MIT License\n'},
            'Copyright (c) 2013 Fake Author',
            1,
            id='archive lacks copyright',
        ),
    ],
)
def test_validate_licenses_probes_github_only_on_copyright_fallback(
    ddev,
    fake_repo,
    monkeypatch: pytest.MonkeyPatch,
    mock_http: MagicMock,
    archive_files: dict[str, bytes],
    expected_copyright: str,
    expected_github_calls: int,
):
    write_requirements(fake_repo.path)
    expected_csv = f'Component,Origin,License,Copyright\n{PACKAGE_NAME},PyPI,MIT,{expected_copyright}\n'
    (fake_repo.path / 'LICENSE-3rdparty.csv').write_text(expected_csv, encoding='utf-8')
    monkeypatch.setattr(licenses_utils, 'ADDITIONAL_LICENSES', set())

    github_calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal github_calls
        url = str(request.url)
        if url == PYPI_URL:
            return pypi_response(author='Fake Author', home_page=GITHUB_REPO_URL)
        elif url == SPDX_URL:
            return spdx_response()
        elif url == TARBALL_URL:
            return httpx.Response(200, content=build_tar_gz(archive_files))
        elif url == GITHUB_API_URL:
            github_calls += 1
            return github_repo_response('2013-08-07T18:25:15Z')
        raise AssertionError(f'Unexpected HTTP request in test: {url}')

    mock_http.side_effect = respond

    result = ddev('validate', 'licenses')

    assert result.exit_code == 0, result.output
    assert github_calls == expected_github_calls


def test_validate_licenses_aborts_with_context_on_github_error(
    ddev,
    fake_repo,
    helpers,
    monkeypatch: pytest.MonkeyPatch,
    mock_http: MagicMock,
):
    write_requirements(fake_repo.path)
    (fake_repo.path / 'LICENSE-3rdparty.csv').write_text(EXPECTED_CSV, encoding='utf-8')
    monkeypatch.setattr(licenses_utils, 'ADDITIONAL_LICENSES', set())

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == PYPI_URL:
            return pypi_response(author='Fake Author', home_page=GITHUB_REPO_URL)
        elif url == SPDX_URL:
            return spdx_response()
        elif url == TARBALL_URL:
            return httpx.Response(200, content=build_tar_gz({f'{PACKAGE_NAME}-{PACKAGE_VERSION}/LICENSE': b'MIT\n'}))
        elif url == GITHUB_API_URL:
            return httpx.Response(403, text='API rate limit exceeded')
        raise AssertionError(f'Unexpected HTTP request in test: {url}')

    mock_http.side_effect = respond

    result = ddev('validate', 'licenses')
    output = helpers.remove_trailing_spaces(result.output)

    assert result.exit_code == 1, output
    assert PACKAGE_NAME in output
    assert GITHUB_REPO_URL in output
    assert 'DD_GITHUB_USER and DD_GITHUB_TOKEN' in output
    assert 'Out of sync' not in output


def test_validate_licenses_out_of_sync_shows_diff(
    ddev,
    fake_repo,
    helpers,
    monkeypatch: pytest.MonkeyPatch,
    mock_http: MagicMock,
):
    write_requirements(fake_repo.path)
    stale_csv = 'Component,Origin,License,Copyright\nfake-package,PyPI,MIT,Copyright (c) 1999 Stale Author\n'
    (fake_repo.path / 'LICENSE-3rdparty.csv').write_text(stale_csv, encoding='utf-8')
    monkeypatch.setattr(licenses_utils, 'ADDITIONAL_LICENSES', set())
    install_license_handlers(mock_http)

    result = ddev('validate', 'licenses')
    output = helpers.remove_trailing_spaces(result.output)

    assert result.exit_code == 1, output
    assert 'Found diff between current file vs expected file:' in output
    assert '-fake-package,PyPI,MIT,Copyright (c) 1999 Stale Author' in output
    assert '+fake-package,PyPI,MIT,Copyright (c) 2020 Fake Author' in output
    assert 'Out of sync, run again with the --sync flag' in output
