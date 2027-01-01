# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


import urllib.error

from requests.exceptions import RequestException
from securesystemslib.exceptions import Error as SecureSystemsLibError
from securesystemslib.exceptions import StorageError, UnsupportedLibraryError
from tuf.api.exceptions import (
    DownloadError,
    DownloadHTTPError,
    DownloadLengthMismatchError,
    LengthOrHashMismatchError,
    RepositoryError,
)

# Exceptions for the CLI module.


class ChecksDownloaderException(Exception):
    """A top level exception type for datadog-checks-downloader module."""


class CLIError(ChecksDownloaderException):
    pass


class NonCanonicalVersion(CLIError):
    def __init__(self, version):
        self.version = version

    def __str__(self):
        return '{}'.format(self.version)


class NonDatadogPackage(CLIError):
    def __init__(self, standard_distribution_name):
        self.standard_distribution_name = standard_distribution_name

    def __str__(self):
        return '{}'.format(self.standard_distribution_name)


class MissingVersion(CLIError):
    """Raised when --version is required but absent (e.g. with --unsafe-disable-verification)."""


# Exceptions for the download module.


class TargetNotFoundError(ChecksDownloaderException):
    """An exception raised when a target is not found."""


class MalformedPointerError(ChecksDownloaderException):
    """Raised when a TUF-signed pointer JSON is invalid or missing fields."""

    def __init__(self, project: str, field: str):
        self.project = project
        self.field = field

    def __str__(self) -> str:
        return f'{self.project}: pointer field {self.field!r} is missing or malformed'


class DigestMismatch(ChecksDownloaderException):
    """Raised when the downloaded wheel's sha256 does not match the pointer."""

    def __init__(self, project: str, expected: str, actual: str):
        self.project = project
        self.expected = expected
        self.actual = actual

    def __str__(self) -> str:
        return f'{self.project}: expected digest {self.expected}, got {self.actual}'


class LengthMismatch(ChecksDownloaderException):
    """Raised when the downloaded wheel's byte length does not match the pointer."""

    def __init__(self, project: str, expected: int, actual: int):
        self.project = project
        self.expected = expected
        self.actual = actual

    def __str__(self) -> str:
        return f'{self.project}: expected length {self.expected}, got {self.actual}'


class IncorrectRootLayoutType(ChecksDownloaderException):
    def __init__(self, found, expected):
        self.found = found
        self.expected = expected

    def __str__(self):
        return (
            "Incorrect type, found {}, expected {}. "
            "Make sure to use the -t/--third-party flag when (and only when) downloading third-party integrations."
            "".format(self.found, self.expected)
        )


class SimpleIndexError(ChecksDownloaderException):
    def __init__(self, standard_distribution_name):
        self.standard_distribution_name = standard_distribution_name

    def __str__(self):
        return '{}'.format(self.standard_distribution_name)


class MissingVersions(SimpleIndexError):
    pass


class NoSuchDatadogPackage(SimpleIndexError):
    pass


class InconsistentSimpleIndex(SimpleIndexError):
    def __init__(self, href, text):
        self.href = href
        self.text = text

    def __str__(self):
        return '{}: {}!={}'.format(self.standard_distribution_name, self.href, self.text)


class NoSuchDatadogPackageVersion(SimpleIndexError):
    def __init__(self, standard_distribution_name, version):
        super(NoSuchDatadogPackageVersion, self).__init__(standard_distribution_name)
        self.version = version

    def __str__(self):
        return '{}-{}'.format(self.standard_distribution_name, self.version)


class DuplicatePackage(SimpleIndexError):
    def __init__(self, standard_distribution_name, version, python_tag):
        super(DuplicatePackage, self).__init__(standard_distribution_name)
        self.version = version
        self.python_tag = python_tag

    def __str__(self):
        return '{}-{}-{}'.format(self.standard_distribution_name, self.version, self.python_tag)


class PythonVersionMismatch(SimpleIndexError):
    def __init__(self, standard_distribution_name, version, this_python, python_tags):
        super(PythonVersionMismatch, self).__init__(standard_distribution_name)
        self.version = version
        self.this_python = this_python
        self.python_tags = python_tags

    def __str__(self):
        return '{}-{}: {} not in {}'.format(
            self.standard_distribution_name, self.version, self.this_python, self.python_tags
        )


class TUFInTotoError(ChecksDownloaderException):
    def __init__(self, target_relpath):
        self.target_relpath = target_relpath

    def __str__(self):
        return '{}'.format(self.target_relpath)


class NoInTotoLinkMetadataFound(TUFInTotoError):
    pass


class NoInTotoRootLayoutPublicKeysFound(TUFInTotoError):
    pass


class RevokedDeveloperOrMachine(TUFInTotoError):
    MSG = "Step 'tag' requires '1' link metadata file(s), found '0'."

    def __init__(self, target_relpath, in_toto_root_layout):
        super(RevokedDeveloperOrMachine, self).__init__(target_relpath)
        self.in_toto_root_layout = in_toto_root_layout

    def __str__(self):
        return '{} ({})'.format(self.target_relpath, self.in_toto_root_layout)


# The download categories of the Agent's install telemetry, matched in order: some integrity errors
# subclass metadata or network errors, and the host failing to read a key or load a library raises
# errors of the verification library. The Agent reports any other value as `other`.
ERROR_CATEGORIES: dict[str, tuple[type[Exception], ...]] = {
    'integrity': (
        DigestMismatch,
        LengthMismatch,
        MalformedPointerError,
        LengthOrHashMismatchError,
        DownloadLengthMismatchError,
    ),
    'not_found': (TargetNotFoundError, NoSuchDatadogPackage, NoSuchDatadogPackageVersion, MissingVersions),
    'metadata': (RepositoryError, InconsistentSimpleIndex, DuplicatePackage),
    'other': (StorageError, UnsupportedLibraryError),
    'verification': (TUFInTotoError, SecureSystemsLibError),
    'network': (DownloadError, RequestException, urllib.error.URLError, TimeoutError),
}


def download_error_category(exc: BaseException) -> str:
    # A file that TUF lists but that isn't uploaded yet, as can happen while a release is published.
    if isinstance(exc, DownloadHTTPError) and exc.status_code == 404:
        return 'not_found'
    for category, errors in ERROR_CATEGORIES.items():
        if isinstance(exc, errors):
            return category
    return 'other'
