# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import urllib.error

import pytest
import requests
from in_toto.exceptions import LinkNotFoundError
from securesystemslib.exceptions import StorageError
from tuf.api.exceptions import (
    DownloadError,
    DownloadLengthMismatchError,
    ExpiredMetadataError,
    LengthOrHashMismatchError,
)

from datadog_checks.downloader.download import TUFDownloader
from datadog_checks.downloader.exceptions import (
    DigestMismatch,
    InconsistentSimpleIndex,
    NoInTotoLinkMetadataFound,
    NoInTotoRootLayoutFound,
    NoSuchDatadogPackageVersion,
    PythonVersionMismatch,
    TargetNotFoundError,
    download_error_category,
)


@pytest.mark.parametrize(
    'exc,expected',
    [
        pytest.param(TargetNotFoundError('missing'), 'not_found', id='target-not-found'),
        pytest.param(NoSuchDatadogPackageVersion('datadog-x', '1.0.0'), 'not_found', id='v1-no-such-version'),
        pytest.param(requests.exceptions.ConnectionError('timeout'), 'network', id='network-connectionerror'),
        pytest.param(DownloadError('boom'), 'network', id='network-downloaderror'),
        pytest.param(TimeoutError('slow'), 'network', id='network-timeout'),
        pytest.param(DigestMismatch('datadog-x', 'a', 'b'), 'integrity', id='digest-mismatch'),
        # TUF's integrity errors subclass its metadata and download errors.
        pytest.param(LengthOrHashMismatchError('boom'), 'integrity', id='tuf-length-or-hash-mismatch'),
        pytest.param(DownloadLengthMismatchError('boom'), 'integrity', id='tuf-download-length-mismatch'),
        pytest.param(ExpiredMetadataError('expired'), 'metadata', id='tuf-expired'),
        pytest.param(InconsistentSimpleIndex('a', 'b'), 'metadata', id='v1-inconsistent-index'),
        pytest.param(NoInTotoLinkMetadataFound('simple/x.whl'), 'verification', id='in-toto-missing-links'),
        pytest.param(LinkNotFoundError('missing'), 'verification', id='in-toto-library'),
        # The host failing to read a key raises an error of the verification library.
        pytest.param(StorageError('cannot read key'), 'other', id='local-storage-error'),
        pytest.param(PythonVersionMismatch('datadog-x', '1.0.0', 'py3', {}), 'other', id='python-mismatch'),
        pytest.param(ValueError('bad pointer'), 'other', id='other'),
    ],
)
def test_download_error_category(exc, expected):
    assert download_error_category(exc) == expected


def test_missing_in_toto_root_layout_is_a_verification_failure(mocker):
    # The root layout is Datadog's to publish, so its absence is not a missing package or version.
    mocker.patch('datadog_checks.downloader.download.Updater')
    downloader = TUFDownloader()
    mocker.patch.object(downloader, '_download_with_tuf', side_effect=TargetNotFoundError('missing'))

    with pytest.raises(NoInTotoRootLayoutFound):
        downloader._TUFDownloader__download_in_toto_root_layout()


@pytest.mark.parametrize('status, raised', [(404, TargetNotFoundError), (503, urllib.error.HTTPError)])
def test_unverified_v1_download_reports_a_missing_file_as_not_found(mocker, status, raised):
    mocker.patch('datadog_checks.downloader.download.Updater')
    downloader = TUFDownloader(disable_verification=True)
    downloader._TUFDownloader__updater._target_base_url = 'https://example.com/targets'
    error = urllib.error.HTTPError('u', status, 'error', {}, None)
    mocker.patch('urllib.request.urlopen', side_effect=error)

    with pytest.raises(raised):
        downloader._download_without_tuf_in_toto('simple/datadog-x/index.html')


def test_non_official_wheel_filter(mocker):
    mocked_wheels = {
        '3.6.1': {'py2.py3': 'datadog_vsphere-3.6.1-py2.py3-none-any.whl'},
        '3.6.2': {'py2.py3': 'datadog_vsphere-3.6.2-py2.py3-none-any.whl'},
        '5.4.0rc2': {'py2.py3': 'datadog_vsphere-5.4.0rc2-py2.py3-none-any.whl'},
        '6.2.2a1': {'py2.py3': 'datadog_vsphere-6.2.2b1-py2.py3-none-any.whl'},
        '6.3.0b1': {'py2.py3': 'datadog_vsphere-6.3.0b1-py2.py3-none-any.whl'},
        '6.3.0pre3': {'py2.py3': 'datadog_vsphere-6.3.0pre1-py2.py3-none-any.whl'},
    }

    downloader = TUFDownloader()
    mock_wheels_call = mocker.patch.object(TUFDownloader, '_TUFDownloader__get_versions', return_value=mocked_wheels)

    integration = "datadog-vsphere"
    result = downloader.get_wheel_relpath(integration)

    mock_wheels_call.assert_called_once()
    assert result == 'simple/datadog-vsphere/datadog_vsphere-3.6.2-py2.py3-none-any.whl'
    assert downloader.wheel_path == f'/targets/{result}'
