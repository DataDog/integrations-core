# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

"""Unit tests for TUFPointerDownloader (v2 repository format) and the v2 CLI surface."""

import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests
from tuf.api.exceptions import DownloadError, DownloadHTTPError

from datadog_checks.downloader import cli
from datadog_checks.downloader.__about__ import __version__
from datadog_checks.downloader.download import TUFDownloader
from datadog_checks.downloader.download_v2 import (
    V2_POINTER_TARGET_DELEGATION,
    V2_POINTER_TARGET_PREFIX,
    TUFPointerDownloader,
)
from datadog_checks.downloader.exceptions import (
    DigestMismatch,
    LengthMismatch,
    MalformedPointerError,
    MissingVersion,
    NonCanonicalVersion,
    NonDatadogPackage,
    NoSuchDatadogPackageVersion,
    TargetNotFoundError,
)

from ._v2_synth_repo import build_delegated_repo, serve_directory, serve_flaky_directory

pytestmark = pytest.mark.offline

PROJECT = 'datadog-postgres'
VERSION = '14.0.0'
WHEEL_NAME = f'datadog_postgres-{VERSION}-py3-none-any.whl'
WHEEL_CONTENT = b'fake wheel bytes for testing'
WHEEL_DIGEST = hashlib.sha256(WHEEL_CONTENT).hexdigest()
WHEEL_LENGTH = len(WHEEL_CONTENT)
REPO_URL = 'https://agent-integration-wheels.datadoghq.com'

POINTER = {
    'digest': WHEEL_DIGEST,
    'length': WHEEL_LENGTH,
    'version': VERSION,
    'repository': REPO_URL,
    'wheel_path': f'/wheels/{PROJECT}/{WHEEL_NAME}',
    'attestation_path': f'/attestations/{PROJECT}/{VERSION}.sigstore.json',
}


def _mock_tuf_updater(pointer: dict) -> MagicMock:
    return _mock_tuf_updater_with_pointer_bytes(json.dumps(pointer).encode())


def _mock_tuf_updater_with_pointer_bytes(pointer_bytes: bytes) -> MagicMock:
    mock_updater = MagicMock()
    mock_updater.get_targetinfo.return_value = MagicMock()

    def fake_download_target(_target_info, dest_path):
        Path(dest_path).parent.mkdir(parents=True, exist_ok=True)
        Path(dest_path).write_bytes(pointer_bytes)

    mock_updater.download_target.side_effect = fake_download_target
    return mock_updater


def _mock_response(content: bytes) -> MagicMock:
    response = MagicMock()
    response.content = content
    response.raise_for_status = MagicMock()
    return response


def _mock_error_response(status_code: int) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.raise_for_status.side_effect = requests.exceptions.HTTPError(response=response)
    return response


@pytest.fixture
def mock_get():
    with patch('datadog_checks.downloader.download_v2.requests.Session.get') as mock:
        mock.return_value = _mock_response(WHEEL_CONTENT)
        yield mock


@pytest.fixture
def mock_updater_cls():
    with patch('datadog_checks.downloader.download_v2.Updater') as mock:
        mock.return_value = _mock_tuf_updater(POINTER)
        yield mock


class TestTargetResolution:
    @pytest.mark.parametrize(
        'version,expected_target',
        [
            pytest.param(VERSION, f'wheelsmith/v1/{PROJECT}/{VERSION}.json', id='explicit-version'),
            pytest.param(None, f'wheelsmith/v1/{PROJECT}/latest.json', id='missing-version'),
        ],
    )
    def test_get_pointer_requests_expected_target(self, mock_get, mock_updater_cls, version, expected_target):
        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        downloader.get_pointer(PROJECT, version=version)

        mock_updater = mock_updater_cls.return_value
        assert mock_updater.get_targetinfo.call_args[0][0] == expected_target


class TestHappyPath:
    def test_download_returns_wheel_path(self, mock_get, mock_updater_cls, tmp_path):
        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        wheel_path = downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)

        assert wheel_path.exists()
        assert wheel_path.read_bytes() == WHEEL_CONTENT
        assert wheel_path.name == WHEEL_NAME

    def test_repository_flag_overrides_pointer_repository(self, mock_get, mock_updater_cls, tmp_path):
        prod_pointer = {**POINTER, 'repository': 'https://agent-integration-wheels-prod.s3.amazonaws.com'}
        mock_updater_cls.return_value = _mock_tuf_updater(prod_pointer)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)

        mock_get.assert_called_once_with(
            f'{REPO_URL}/wheels/{PROJECT}/{WHEEL_NAME}',
            timeout=60,
        )


class TestTargetNotFound:
    def test_raises_when_tuf_target_absent(self, mock_get, mock_updater_cls):
        mock_updater = MagicMock()
        mock_updater.get_targetinfo.return_value = None
        mock_updater_cls.return_value = mock_updater

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(TargetNotFoundError, match=PROJECT):
            downloader.get_pointer(PROJECT, version='99.99.99')


class TestDigestMismatch:
    def test_raises_on_corrupted_wheel(self, mock_get, mock_updater_cls, tmp_path):
        tampered = b'tampered bytes that match the pointer length'[:WHEEL_LENGTH]
        mock_get.return_value = _mock_response(tampered)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(DigestMismatch, match=PROJECT):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        assert not (tmp_path / WHEEL_NAME).exists()


class TestLengthMismatch:
    def test_raises_when_pointer_length_does_not_match_wheel(self, mock_get, mock_updater_cls, tmp_path):
        bad_pointer = {**POINTER, 'length': WHEEL_LENGTH + 1}
        mock_updater_cls.return_value = _mock_tuf_updater(bad_pointer)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(LengthMismatch) as exc_info:
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        assert exc_info.value.expected == WHEEL_LENGTH + 1
        assert exc_info.value.actual == WHEEL_LENGTH
        assert not (tmp_path / WHEEL_NAME).exists()


class TestMalformedPointer:
    @pytest.mark.parametrize('missing_key', ['digest', 'length', 'wheel_path'])
    def test_raises_when_required_key_missing(self, mock_get, mock_updater_cls, tmp_path, missing_key):
        broken_pointer = {k: v for k, v in POINTER.items() if k != missing_key}
        mock_updater_cls.return_value = _mock_tuf_updater(broken_pointer)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(MalformedPointerError, match=missing_key):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)

    def test_raises_when_wheel_path_missing_leading_slash(self, mock_get, mock_updater_cls, tmp_path):
        no_slash_pointer = {**POINTER, 'wheel_path': f'wheels/{PROJECT}/{WHEEL_NAME}'}
        mock_updater_cls.return_value = _mock_tuf_updater(no_slash_pointer)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(MalformedPointerError, match='wheel_path'):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        mock_get.assert_not_called()

    @pytest.mark.parametrize(
        'pointer_bytes',
        [
            pytest.param(b'["digest", "length", "wheel_path"]', id='list'),
            pytest.param(b'"not an object"', id='string'),
            pytest.param(b'{"digest": ', id='not-json'),
        ],
    )
    def test_raises_when_pointer_payload_is_not_object(self, mock_get, mock_updater_cls, tmp_path, pointer_bytes):
        mock_updater_cls.return_value = _mock_tuf_updater_with_pointer_bytes(pointer_bytes)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(MalformedPointerError, match='pointer'):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        mock_get.assert_not_called()

    @pytest.mark.parametrize(
        'wheel_path',
        [
            pytest.param(f'//evil.example.com/wheels/{PROJECT}/{WHEEL_NAME}', id='scheme-bypass-double-slash'),
            pytest.param(f'/wheels/../{PROJECT}/{WHEEL_NAME}', id='parent-dir-segment'),
            pytest.param(f'/wheels/{PROJECT}/../{WHEEL_NAME}', id='parent-dir-segment-trailing'),
            pytest.param(f'/wheels//{PROJECT}/{WHEEL_NAME}', id='empty-segment'),
        ],
    )
    def test_rejects_path_traversal_or_scheme_bypass_in_wheel_path(
        self, mock_get, mock_updater_cls, tmp_path, wheel_path
    ):
        bad_pointer = {**POINTER, 'wheel_path': wheel_path}
        mock_updater_cls.return_value = _mock_tuf_updater(bad_pointer)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(MalformedPointerError, match='wheel_path'):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        mock_get.assert_not_called()

    @pytest.mark.parametrize(
        'pointer_digest',
        [
            pytest.param(123, id='non-string'),
            pytest.param('not-hex!' * 8, id='non-hex'),
            pytest.param('a' * 63, id='too-short'),
            pytest.param('a' * 65, id='too-long'),
            pytest.param(WHEEL_DIGEST.upper(), id='uppercase'),
        ],
    )
    def test_rejects_invalid_digest(self, mock_get, mock_updater_cls, tmp_path, pointer_digest):
        bad_pointer = {**POINTER, 'digest': pointer_digest}
        mock_updater_cls.return_value = _mock_tuf_updater(bad_pointer)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(MalformedPointerError, match='digest'):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        mock_get.assert_not_called()

    @pytest.mark.parametrize(
        'pointer_length',
        [
            pytest.param('27', id='string'),
            pytest.param(-1, id='negative'),
            pytest.param(True, id='bool-true'),
            pytest.param(None, id='none'),
        ],
    )
    def test_rejects_invalid_length(self, mock_get, mock_updater_cls, tmp_path, pointer_length):
        bad_pointer = {**POINTER, 'length': pointer_length}
        mock_updater_cls.return_value = _mock_tuf_updater(bad_pointer)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(MalformedPointerError, match='length'):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        mock_get.assert_not_called()

    def test_extra_unknown_keys_are_forward_compatible(self, mock_get, mock_updater_cls, tmp_path):
        forward_compat = {**POINTER, 'future_feature': {'enabled': True}, 'signing_metadata_url': '/x'}
        mock_updater_cls.return_value = _mock_tuf_updater(forward_compat)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        wheel_path = downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        assert wheel_path.read_bytes() == WHEEL_CONTENT

    def test_zero_length_wheel_is_allowed(self, mock_get, mock_updater_cls, tmp_path):
        empty_digest = hashlib.sha256(b'').hexdigest()
        empty_pointer = {**POINTER, 'digest': empty_digest, 'length': 0}
        mock_updater_cls.return_value = _mock_tuf_updater(empty_pointer)
        mock_get.return_value = _mock_response(b'')

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        wheel_path = downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        assert wheel_path.read_bytes() == b''


class TestNetworkErrorMidDownload:
    def test_http_error_propagates(self, mock_get, mock_updater_cls, tmp_path):
        mock_get.return_value = _mock_error_response(404)

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(requests.exceptions.HTTPError):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)

    def test_connection_error_propagates(self, mock_get, mock_updater_cls, tmp_path):
        mock_get.side_effect = requests.exceptions.ConnectionError('unreachable')

        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        with pytest.raises(requests.exceptions.ConnectionError):
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)


class TestWheelFetchRetry:
    """The v2 downloader retries transient 5xx errors on the wheel GET too, not just metadata.

    Exercised against a real local server, not a mock: retries happen inside requests/urllib3's
    own HTTPAdapter, invisible to anything that mocks Session.get itself.
    """

    def _repo_with_wheel(self, tmp_path: Path) -> Path:
        wheel_dir = tmp_path / 'repo' / 'wheels' / PROJECT
        wheel_dir.mkdir(parents=True)
        (wheel_dir / WHEEL_NAME).write_bytes(WHEEL_CONTENT)
        return tmp_path / 'repo'

    def test_survives_transient_5xx_then_succeeds(self, mock_updater_cls, tmp_path):
        repo = self._repo_with_wheel(tmp_path)
        mock_updater_cls.return_value = _mock_tuf_updater(POINTER)

        with serve_flaky_directory(
            repo, fail_path=f'/wheels/{PROJECT}/{WHEEL_NAME}', fail_count=2, fail_status=504
        ) as url:
            downloader = TUFPointerDownloader(repository_url=url)
            wheel_path = downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)

        assert wheel_path.read_bytes() == WHEEL_CONTENT

    def test_raises_with_original_status_once_retries_are_exhausted(self, mock_updater_cls, tmp_path):
        repo = self._repo_with_wheel(tmp_path)
        mock_updater_cls.return_value = _mock_tuf_updater(POINTER)

        with serve_flaky_directory(
            repo, fail_path=f'/wheels/{PROJECT}/{WHEEL_NAME}', fail_count=10, fail_status=504
        ) as url:
            downloader = TUFPointerDownloader(repository_url=url)
            with pytest.raises(requests.exceptions.HTTPError) as exc_info:
                downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)

        assert exc_info.value.response.status_code == 504


class TestWheelPathWithinRepository:
    """The wheel's path within the repository is reported to the Agent, even when the download then fails."""

    POINTER_WHEEL_PATH = f'/wheels/{PROJECT}/republished/{WHEEL_NAME}'

    @pytest.mark.parametrize('content', [WHEEL_CONTENT, b'tampered'], ids=['verified', 'digest-mismatch'])
    def test_verified_download_reports_the_pointer_path(self, mock_get, mock_updater_cls, tmp_path, content):
        mock_updater_cls.return_value = _mock_tuf_updater({**POINTER, 'wheel_path': self.POINTER_WHEEL_PATH})
        mock_get.return_value = _mock_response(content)
        downloader = TUFPointerDownloader(repository_url=REPO_URL)

        try:
            downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)
        except (DigestMismatch, LengthMismatch):
            pass

        assert downloader.wheel_path == self.POINTER_WHEEL_PATH

    def test_unverified_download_reports_the_direct_path(self, mock_get, tmp_path):
        downloader = TUFPointerDownloader(repository_url=REPO_URL, disable_verification=True)

        downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)

        assert downloader.wheel_path == f'/wheels/{PROJECT}/{WHEEL_NAME}'


class TestDisableVerification:
    def test_directly_downloads_wheel_without_tuf_or_digest_checks(self, mock_get, mock_updater_cls, tmp_path):
        content = b'bytes not matching any signed pointer'
        mock_get.return_value = _mock_response(content)

        downloader = TUFPointerDownloader(repository_url=REPO_URL, disable_verification=True)
        wheel_path = downloader.download(PROJECT, version=VERSION, dest_dir=tmp_path)

        mock_get.assert_called_once_with(
            f'{REPO_URL}/wheels/{PROJECT}/{WHEEL_NAME}',
            timeout=60,
        )
        assert wheel_path.name == WHEEL_NAME
        assert wheel_path.read_bytes() == content
        mock_updater_cls.assert_not_called()

    def test_direct_download_requires_explicit_version(self, tmp_path):
        downloader = TUFPointerDownloader(repository_url=REPO_URL, disable_verification=True)
        with pytest.raises(MissingVersion, match='requires an explicit --version'):
            downloader.download(PROJECT, dest_dir=tmp_path)


class TestUpdaterContract:
    """Lock in the v2 target-path storage contract."""

    def test_get_targetinfo_called_with_prefixed_path_only(self, mock_get, mock_updater_cls):
        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        downloader.get_pointer(PROJECT, version=VERSION)

        mock_updater = mock_updater_cls.return_value
        call = mock_updater.get_targetinfo.call_args
        assert call.args == (f'wheelsmith/v1/{PROJECT}/{VERSION}.json',)
        assert call.kwargs == {}

    def test_target_path_uses_stable_wheelsmith_namespace(self, mock_get, mock_updater_cls):
        downloader = TUFPointerDownloader(repository_url=REPO_URL)
        downloader.get_pointer(PROJECT, version=VERSION)

        target_path = mock_updater_cls.return_value.get_targetinfo.call_args.args[0]
        assert target_path.startswith('wheelsmith/v1/')
        assert not target_path.startswith('targets/')
        assert not target_path.startswith('wheels-signer-')


def _patch_bootstrap_to_use(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make TUFPointerDownloader trust the synthetic repo's root.json instead of the bundled one."""

    def fake_bootstrap(self, metadata_dir: Path) -> None:
        (metadata_dir / 'root.json').write_bytes((repo_root / 'metadata' / 'root.json').read_bytes())

    monkeypatch.setattr(TUFPointerDownloader, '_bootstrap_metadata_dir', fake_bootstrap)


def _make_pointer_target(project: str, version: str) -> tuple[str, bytes, dict]:
    wheel = b'synthetic wheel for delegation test'
    wheel_name = f'{project.replace("-", "_")}-{version}-py3-none-any.whl'
    pointer = {
        'digest': hashlib.sha256(wheel).hexdigest(),
        'length': len(wheel),
        'version': version,
        'repository': REPO_URL,
        'wheel_path': f'/wheels/{project}/{wheel_name}',
    }
    return wheel_name, wheel, pointer


class TestDelegationTraversal:
    """Test v2 target resolution through delegated TUF metadata."""

    def test_resolves_through_paths_delegation_without_naming_role(self, monkeypatch, tmp_path):
        project, version = 'datadog-postgres', '14.0.0'
        _, _, pointer = _make_pointer_target(project, version)

        repo = tmp_path / 'repo'
        build_delegated_repo(
            repo,
            delegated_targets={f'{V2_POINTER_TARGET_PREFIX}/{project}/{version}.json': json.dumps(pointer).encode()},
            delegated_role_name=V2_POINTER_TARGET_DELEGATION,
            paths=[f'{V2_POINTER_TARGET_PREFIX}/{project}/*'],
        )
        _patch_bootstrap_to_use(repo, monkeypatch)

        with serve_directory(repo) as url:
            downloader = TUFPointerDownloader(repository_url=url)
            assert downloader.get_pointer(project, version=version) == pointer

    def test_resolves_through_hash_prefix_delegation(self, monkeypatch, tmp_path):
        project, version = 'datadog-postgres', '14.0.0'
        target_path = f'{V2_POINTER_TARGET_PREFIX}/{project}/{version}.json'
        _, _, pointer = _make_pointer_target(project, version)

        prefix = hashlib.sha256(target_path.encode()).hexdigest()[:2]

        repo = tmp_path / 'repo'
        build_delegated_repo(
            repo,
            delegated_targets={target_path: json.dumps(pointer).encode()},
            delegated_role_name=V2_POINTER_TARGET_DELEGATION,
            path_hash_prefixes=[prefix],
        )
        _patch_bootstrap_to_use(repo, monkeypatch)

        with serve_directory(repo) as url:
            downloader = TUFPointerDownloader(repository_url=url)
            assert downloader.get_pointer(project, version=version) == pointer

    def test_unmatched_target_path_raises_not_found(self, monkeypatch, tmp_path):
        project, version = 'datadog-postgres', '14.0.0'
        _, _, pointer = _make_pointer_target(project, version)

        repo = tmp_path / 'repo'
        build_delegated_repo(
            repo,
            delegated_targets={f'{V2_POINTER_TARGET_PREFIX}/{project}/{version}.json': json.dumps(pointer).encode()},
            delegated_role_name=V2_POINTER_TARGET_DELEGATION,
            paths=[f'{V2_POINTER_TARGET_PREFIX}/datadog-postgres/*'],
        )
        _patch_bootstrap_to_use(repo, monkeypatch)

        with serve_directory(repo) as url:
            downloader = TUFPointerDownloader(repository_url=url)
            with pytest.raises(TargetNotFoundError, match='datadog-redis'):
                downloader.get_pointer('datadog-redis', version=version)


class TestTransientMetadataError:
    """The v2 downloader retries transient 5xx errors from the TUF metadata server."""

    def _build_repo(self, tmp_path, monkeypatch, project: str, version: str) -> tuple[Path, dict]:
        _, _, pointer = _make_pointer_target(project, version)
        repo = tmp_path / 'repo'
        build_delegated_repo(
            repo,
            delegated_targets={f'{V2_POINTER_TARGET_PREFIX}/{project}/{version}.json': json.dumps(pointer).encode()},
            delegated_role_name=V2_POINTER_TARGET_DELEGATION,
            paths=[f'{V2_POINTER_TARGET_PREFIX}/{project}/*'],
        )
        _patch_bootstrap_to_use(repo, monkeypatch)
        return repo, pointer

    @pytest.mark.parametrize('fail_status', [504, 524], ids=['gateway-timeout', 'cloudflare-origin-timeout'])
    def test_get_pointer_survives_transient_5xx_on_metadata_fetch(self, monkeypatch, tmp_path, fail_status):
        project, version = 'datadog-postgres', '14.0.0'
        repo, pointer = self._build_repo(tmp_path, monkeypatch, project, version)

        with serve_flaky_directory(
            repo, fail_path='/metadata/timestamp.json', fail_count=2, fail_status=fail_status
        ) as url:
            downloader = TUFPointerDownloader(repository_url=url)
            assert downloader.get_pointer(project, version=version) == pointer

    def test_get_pointer_raises_once_retries_are_exhausted(self, monkeypatch, tmp_path):
        project, version = 'datadog-postgres', '14.0.0'
        repo, _ = self._build_repo(tmp_path, monkeypatch, project, version)

        with serve_flaky_directory(repo, fail_path='/metadata/timestamp.json', fail_count=10, fail_status=504) as url:
            downloader = TUFPointerDownloader(repository_url=url)
            with pytest.raises(DownloadHTTPError) as exc_info:
                downloader.get_pointer(project, version=version)
        assert exc_info.value.status_code == 504


class TestInstantiateV2Downloader:
    def test_rejects_non_datadog_package(self, monkeypatch):
        monkeypatch.setattr('sys.argv', ['downloader', 'requests'])
        with pytest.raises(NonDatadogPackage, match='requests'):
            cli.instantiate_v2_downloader()

    def test_rejects_non_canonical_version(self, monkeypatch):
        monkeypatch.setattr('sys.argv', ['downloader', 'datadog-postgres', '--version', 'banana'])
        with pytest.raises(NonCanonicalVersion, match='banana'):
            cli.instantiate_v2_downloader()

    def test_does_not_warn_when_v1_compat_flags_are_parsed(self, monkeypatch, capsys):
        monkeypatch.setattr('sys.argv', ['downloader', 'datadog-postgres', '--type', 'core', '--ignore-python-version'])
        cli.instantiate_v2_downloader()
        assert capsys.readouterr().err == ''

    def test_warns_for_v1_compat_flags_in_strict_v2_mode(self, monkeypatch, capsys):
        monkeypatch.setattr(
            'sys.argv', ['downloader', 'datadog-postgres', '--v2', '--type', 'core', '--ignore-python-version']
        )
        _, _, _, args = cli.instantiate_v2_downloader()
        cli.warn_v2_ignored_args(args)
        stderr = capsys.readouterr().err
        assert 'WARNING: --type' in stderr
        assert 'NOTE: --ignore-python-version' in stderr

    def test_force_flag_is_silently_ignored(self, monkeypatch, capsys):
        monkeypatch.setattr('sys.argv', ['downloader', 'datadog-postgres', '--force'])
        cli.instantiate_v2_downloader()
        assert capsys.readouterr().err == ''


class TestCliDownloadFallback:
    """Covers the cli.download() v2-attempt-then-v1-fallback orchestration."""

    def test_strict_v2_raises_on_v2_failure(self, monkeypatch):
        monkeypatch.setattr('sys.argv', ['downloader', 'datadog-postgres', '--v2'])
        monkeypatch.setattr(cli, 'run_v2_downloader', MagicMock(side_effect=TargetNotFoundError('missing')))
        v1 = MagicMock()
        monkeypatch.setattr(cli, 'run_downloader', v1)
        monkeypatch.setattr(cli, 'instantiate_downloader', MagicMock(return_value=(None, None, None, None)))

        with pytest.raises(TargetNotFoundError):
            cli.download()
        v1.assert_not_called()

    @pytest.mark.parametrize(
        'fallback_exc',
        [
            pytest.param(MissingVersion('missing'), id='missing-version'),
            pytest.param(TargetNotFoundError('missing'), id='target-not-found'),
            pytest.param(DownloadError('unreachable'), id='download-error'),
            pytest.param(TimeoutError('slow'), id='timeout-error'),
            pytest.param(requests.exceptions.ConnectionError('unreachable'), id='connection-error'),
        ],
    )
    def test_default_falls_back_to_v1_on_expected_v2_failures(self, monkeypatch, fallback_exc):
        monkeypatch.setattr('sys.argv', ['downloader', 'datadog-postgres'])
        monkeypatch.setattr(cli, 'run_v2_downloader', MagicMock(side_effect=fallback_exc))
        v1 = MagicMock()
        monkeypatch.setattr(cli, 'run_downloader', v1)
        monkeypatch.setattr(cli, 'instantiate_downloader', MagicMock(return_value=('d', 'n', 'v', False)))

        cli.download()
        v1.assert_called_once_with('d', 'n', 'v', False)

    def test_default_unsafe_disable_verification_without_version_falls_back_to_v1(self, monkeypatch):
        monkeypatch.setattr('sys.argv', ['downloader', 'datadog-postgres', '--unsafe-disable-verification'])
        monkeypatch.setattr(cli, 'run_v2_downloader', MagicMock(side_effect=MissingVersion('missing')))
        v1 = MagicMock()
        monkeypatch.setattr(cli, 'run_downloader', v1)
        monkeypatch.setattr(cli, 'instantiate_downloader', MagicMock(return_value=('d', 'n', None, False)))

        cli.download()
        v1.assert_called_once_with('d', 'n', None, False)

    def test_non_datadog_package_does_not_fall_back_to_v1(self, monkeypatch):
        monkeypatch.setattr('sys.argv', ['downloader', 'requests'])
        v1 = MagicMock()
        monkeypatch.setattr(cli, 'run_downloader', v1)
        monkeypatch.setattr(cli, 'instantiate_downloader', MagicMock())

        with pytest.raises(NonDatadogPackage):
            cli.download()
        v1.assert_not_called()

    @pytest.mark.parametrize(
        'integrity_exc',
        [
            pytest.param(DigestMismatch(PROJECT, 'a', 'b'), id='digest-mismatch'),
            pytest.param(LengthMismatch(PROJECT, 1, 2), id='length-mismatch'),
            pytest.param(MalformedPointerError(PROJECT, 'digest'), id='malformed-pointer'),
        ],
    )
    def test_integrity_errors_do_not_fall_back_to_v1(self, monkeypatch, integrity_exc):
        monkeypatch.setattr('sys.argv', ['downloader', 'datadog-postgres'])
        monkeypatch.setattr(cli, 'run_v2_downloader', MagicMock(side_effect=integrity_exc))
        v1 = MagicMock()
        monkeypatch.setattr(cli, 'run_downloader', v1)
        monkeypatch.setattr(cli, 'instantiate_downloader', MagicMock())

        with pytest.raises(type(integrity_exc)):
            cli.download()
        v1.assert_not_called()


class TestDownloadResultFile:
    """Covers the summary that the Agent requests with --result-file for its install telemetry."""

    V2_WHEEL_PATH = f'/wheels/{PROJECT}/{WHEEL_NAME}'
    V1_WHEEL_PATH = f'/targets/simple/{PROJECT}/datadog_postgres-{VERSION}-py2.py3-none-any.whl'

    @pytest.fixture
    def result_file(self, monkeypatch, tmp_path):
        path = tmp_path / 'result.json'
        monkeypatch.setattr('sys.argv', ['downloader', PROJECT, '--result-file', str(path)])
        monkeypatch.setattr(cli, 'instantiate_downloader', MagicMock(return_value=('d', 'n', 'v', False)))
        # Each reading of the clock advances it by 1.5 s, so that every attempt takes 1500 ms.
        ticks = iter(range(0, 3000, 3))
        monkeypatch.setattr(cli, 'time', MagicMock(monotonic=lambda: next(ticks) / 2))
        return path

    @staticmethod
    def v2_serves(wheel_path=V2_WHEEL_PATH, exc=None):
        def run(downloader, *_):
            downloader.wheel_path = wheel_path
            if exc is not None:
                raise exc

        return MagicMock(side_effect=run)

    def test_v2_serves_the_wheel(self, monkeypatch, result_file):
        monkeypatch.setattr(cli, 'run_v2_downloader', self.v2_serves())

        cli.download()

        assert json.loads(result_file.read_text()) == {
            'report_version': 1,
            'downloader_version': __version__,
            'wheel_path': self.V2_WHEEL_PATH,
            'v2': {'result': 'success', 'duration_ms': 1500},
            'v1': {'result': 'skipped'},
        }

    def test_v1_serves_the_wheel_after_v2_fails(self, monkeypatch, result_file):
        monkeypatch.setattr(cli, 'run_v2_downloader', MagicMock(side_effect=DownloadError('unreachable')))
        monkeypatch.setattr(cli, 'run_downloader', MagicMock(return_value=self.V1_WHEEL_PATH))

        cli.download()

        assert json.loads(result_file.read_text()) == {
            'report_version': 1,
            'downloader_version': __version__,
            'wheel_path': self.V1_WHEEL_PATH,
            'v2': {'result': 'failure', 'exception_class': 'DownloadError', 'duration_ms': 1500},
            'v1': {'result': 'success', 'duration_ms': 1500},
        }

    def test_v2_failure_that_does_not_fall_back(self, monkeypatch, result_file):
        exc = DigestMismatch(PROJECT, 'a', 'b')
        monkeypatch.setattr(cli, 'run_v2_downloader', self.v2_serves(exc=exc))

        with pytest.raises(DigestMismatch):
            cli.download()

        assert json.loads(result_file.read_text()) == {
            'report_version': 1,
            'downloader_version': __version__,
            'wheel_path': self.V2_WHEEL_PATH,
            'error_category': 'integrity',
            'v2': {'result': 'failure', 'exception_class': 'DigestMismatch', 'duration_ms': 1500},
            'v1': {'result': 'skipped'},
        }

    @pytest.mark.parametrize(
        'v1_exc, exception_class, error_category',
        [
            pytest.param(NoSuchDatadogPackageVersion(PROJECT, VERSION), 'NoSuchDatadogPackageVersion', 'not_found'),
            # The v1 check that refuses a core integration as extras exits instead of raising.
            pytest.param(SystemExit(1), 'SystemExit', 'other', id='system-exit'),
        ],
    )
    def test_both_repositories_fail(self, monkeypatch, result_file, v1_exc, exception_class, error_category):
        # v2 found the wheel but couldn't fetch it, so its path must not be reported as v1's.
        monkeypatch.setattr(cli, 'run_v2_downloader', self.v2_serves(exc=DownloadError('unreachable')))
        monkeypatch.setattr(cli, 'run_downloader', MagicMock(side_effect=v1_exc))

        with pytest.raises(type(v1_exc)):
            cli.download()

        assert json.loads(result_file.read_text()) == {
            'report_version': 1,
            'downloader_version': __version__,
            'error_category': error_category,
            'v2': {'result': 'failure', 'exception_class': 'DownloadError', 'duration_ms': 1500},
            'v1': {'result': 'failure', 'exception_class': exception_class, 'duration_ms': 1500},
        }

    def test_v1_failure_after_resolving_the_wheel_reports_its_path(self, monkeypatch, result_file, mocker):
        monkeypatch.setattr(cli, 'run_v2_downloader', MagicMock(side_effect=DownloadError('unreachable')))
        mocker.patch('datadog_checks.downloader.download.Updater')
        v1 = TUFDownloader()
        mocker.patch.object(
            v1,
            '_TUFDownloader__get_versions',
            return_value={VERSION: {'py2.py3': self.V1_WHEEL_PATH.rsplit('/', 1)[1]}},
        )
        mocker.patch.object(v1, 'download', side_effect=TimeoutError('slow'))
        monkeypatch.setattr(cli, 'instantiate_downloader', MagicMock(return_value=(v1, PROJECT, VERSION, False)))

        with pytest.raises(TimeoutError):
            cli.download()

        assert json.loads(result_file.read_text()) == {
            'report_version': 1,
            'downloader_version': __version__,
            'wheel_path': self.V1_WHEEL_PATH,
            'error_category': 'network',
            'v2': {'result': 'failure', 'exception_class': 'DownloadError', 'duration_ms': 1500},
            'v1': {'result': 'failure', 'exception_class': 'TimeoutError', 'duration_ms': 1500},
        }

    def test_invalid_arguments_skip_both_repositories(self, monkeypatch, tmp_path):
        path = tmp_path / 'result.json'
        monkeypatch.setattr('sys.argv', ['downloader', 'requests', '--result-file', str(path)])

        with pytest.raises(NonDatadogPackage):
            cli.download()

        assert json.loads(path.read_text()) == {
            'report_version': 1,
            'downloader_version': __version__,
            'error_category': 'other',
            'v2': {'result': 'skipped'},
            'v1': {'result': 'skipped'},
        }

    def test_unwritable_result_file_does_not_fail_the_download(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(
            'sys.argv',
            ['downloader', PROJECT, '--result-file', str(tmp_path / 'missing-dir' / 'result.json')],
        )
        monkeypatch.setattr(cli, 'run_v2_downloader', MagicMock(side_effect=lambda *_: print('/tmp/wheel.whl')))

        cli.download()

        assert capsys.readouterr().out == '/tmp/wheel.whl\n'

    def test_v1_fallback_accepts_the_result_file_flag(self, monkeypatch, tmp_path):
        # The v1 fallback parses the same command line, so it must not reject the flag.
        monkeypatch.setattr('sys.argv', ['downloader', PROJECT, '--result-file', str(tmp_path / 'r.json')])
        monkeypatch.setattr(cli, 'TUFDownloader', MagicMock())

        _, name, _, _ = cli.instantiate_downloader()

        assert name == PROJECT

    def test_v1_reports_the_wheel_path_within_the_repository(self, capsys):
        tuf_downloader = MagicMock()
        tuf_downloader.get_wheel_relpath.return_value = self.V1_WHEEL_PATH.removeprefix('/targets/')
        tuf_downloader.download.return_value = '/opt/datadog-agent/repositories/wheel.whl'

        assert cli.run_downloader(tuf_downloader, PROJECT, VERSION, False) == self.V1_WHEEL_PATH
        assert capsys.readouterr().out == '/opt/datadog-agent/repositories/wheel.whl\n'
