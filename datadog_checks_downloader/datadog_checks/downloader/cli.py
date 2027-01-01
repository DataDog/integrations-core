# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

# 1st party.
import argparse
import json
import logging
import os
import re
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress

# 2nd party.
from requests.exceptions import RequestException
from tuf.api.exceptions import DownloadError

from .__about__ import __version__
from .download import DEFAULT_ROOT_LAYOUT_TYPE, REPOSITORY_URL_PREFIX, ROOT_LAYOUTS, TUFDownloader
from .download_v2 import V2_REPOSITORY_URL, TUFPointerDownloader
from .exceptions import (
    CLIError,
    MissingVersion,
    NonCanonicalVersion,
    NonDatadogPackage,
    TargetNotFoundError,
    download_error_category,
)

V2_FALLBACK_ERRORS: tuple[type[BaseException], ...] = (
    MissingVersion,
    TargetNotFoundError,
    DownloadError,
    TimeoutError,
    RequestException,
)

# Private module functions.


def __is_canonical(version):
    """
    https://www.python.org/dev/peps/pep-0440/#appendix-b-parsing-version-strings-with-regular-expressions
    """

    P = r'^([1-9]\d*!)?(0|[1-9]\d*)(\.(0|[1-9]\d*))*((a|b|rc)(0|[1-9]\d*))?(\.post(0|[1-9]\d*))?(\.dev(0|[1-9]\d*))?$'
    return re.match(P, version) is not None


@contextmanager
def _attempt(result: dict, repository: str) -> Iterator[None]:
    """Record in `result` the outcome and duration of a download attempt on `repository`."""
    start = time.monotonic()
    try:
        yield
        result[repository] = {'result': 'success'}
    except BaseException as exc:
        # The class name only, never the message, which can contain paths or URLs.
        result[repository] = {'result': 'failure', 'exception_class': type(exc).__name__}
        raise
    finally:
        result[repository]['duration_ms'] = round((time.monotonic() - start) * 1000)


def __find_shipped_integrations():
    # Recurse up from site-packages until we find the Agent root directory.
    # The relative path differs between operating systems.
    root = os.path.dirname(os.path.abspath(__file__))
    filename = 'requirements-agent-release.txt'

    integrations = set()

    while True:
        file_path = os.path.join(root, filename)
        if os.path.isfile(file_path):
            break

        new_root = os.path.dirname(root)
        if new_root == root:
            return integrations

        root = new_root

    with open(file_path, 'rb') as f:
        contents = f.read().decode('utf-8')

    for line in contents.splitlines():
        integration, separator, _ = line.strip().partition('==')
        if separator:
            integrations.add(integration)

    return integrations


def instantiate_downloader():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        'standard_distribution_name', type=str, help='Standard distribution name of the desired Datadog check.'
    )

    parser.add_argument(
        '--repository', type=str, default=REPOSITORY_URL_PREFIX, help='The complete URL prefix for the TUF repository.'
    )

    parser.add_argument('--version', type=str, default=None, help='The version number of the desired Datadog check.')

    parser.add_argument(
        '--type',
        type=str,
        default=DEFAULT_ROOT_LAYOUT_TYPE,
        choices=list(ROOT_LAYOUTS),
        help='The type of integration.',
    )

    parser.add_argument(
        '--force', action='store_true', help='Force download even if the type of integration may be incorrect.'
    )

    parser.add_argument(
        '--unsafe-disable-verification',
        action='store_true',
        help=(
            'Disable TUF and in-toto integrity verification. '
            'To use only if TUF or in-toto verification fails due to a bug and not an attack.'
        ),
    )

    parser.add_argument('--ignore-python-version', action='store_true', help='Ignore Python version requirements.')

    # Accepted so that the v1 fallback can parse the same command line; download() writes the file.
    parser.add_argument('--result-file')

    parser.add_argument(
        '-v', '--verbose', action='count', default=0, help='Show verbose information about TUF and in-toto.'
    )

    args = parser.parse_args()
    repository_url_prefix = args.repository
    standard_distribution_name = args.standard_distribution_name
    version = args.version
    root_layout_type = args.type
    force = args.force
    ignore_python_version = args.ignore_python_version
    verbose = args.verbose

    if not standard_distribution_name.startswith('datadog-'):
        raise NonDatadogPackage(standard_distribution_name)

    if version and not __is_canonical(version):
        raise NonCanonicalVersion(version)

    if root_layout_type != 'core':
        shipped_integrations = __find_shipped_integrations()
        if standard_distribution_name in shipped_integrations:
            sys.stderr.write(
                '{}: {} is a known core integration'.format('WARNING' if force else 'ERROR', standard_distribution_name)
            )
            sys.stderr.flush()

            if not force:
                sys.exit(1)

    tuf_downloader = TUFDownloader(
        repository_url_prefix=repository_url_prefix,
        root_layout_type=root_layout_type,
        verbose=verbose,
        disable_verification=args.unsafe_disable_verification,
    )

    return tuf_downloader, standard_distribution_name, version, ignore_python_version


def run_downloader(tuf_downloader, standard_distribution_name, version, ignore_python_version):
    wheel_relpath = tuf_downloader.get_wheel_relpath(
        standard_distribution_name, version=version, ignore_python_version=ignore_python_version
    )
    wheel_abspath = tuf_downloader.download(wheel_relpath)
    print(wheel_abspath)  # pylint: disable=print-statement


# Public module functions.


def download() -> None:
    # Read on its own, so that the result is written even when parsing the other arguments fails, and made
    # absolute, since v1's in-toto verification changes the working directory.
    result_parser = argparse.ArgumentParser(add_help=False)
    result_parser.add_argument('--result-file')
    result_file = result_parser.parse_known_args()[0].result_file
    result_file = result_file and os.path.abspath(result_file)
    result: dict = {
        'report_version': 1,  # Increased only on breaking changes to this format.
        'downloader_version': __version__,
        'wheel_path': None,
        'v2': {'result': 'skipped'},
        'v1': {'result': 'skipped'},
    }
    try:
        _download(result)
    except BaseException as exc:
        result['error_category'] = download_error_category(exc)
        raise
    finally:
        if result_file:
            # Best effort: writing the result must never fail the download.
            with suppress(OSError), open(result_file, 'w', encoding='utf-8') as f:
                json.dump(result, f)


def _download(result: dict) -> None:
    downloader, name, version, args = instantiate_v2_downloader()

    def run_v2() -> None:
        try:
            with _attempt(result, 'v2'):
                run_v2_downloader(downloader, name, version)
        finally:
            result['wheel_path'] = downloader.wheel_path

    if args.v2:
        warn_v2_ignored_args(args)
        run_v2()
        return

    try:
        run_v2()
    except V2_FALLBACK_ERRORS as exc:
        # Integrity failures (DigestMismatch / LengthMismatch / MalformedPointerError) are
        # intentionally not in V2_FALLBACK_ERRORS — they must propagate, not be masked by v1.
        logging.getLogger(__name__).info(
            'v2 download failed (%s, %s: %s), falling back to v1',
            download_error_category(exc),
            type(exc).__name__,
            exc,
        )
        v1_downloader = None
        try:
            with _attempt(result, 'v1'):
                v1_downloader, *v1_args = instantiate_downloader()
                run_downloader(v1_downloader, *v1_args)
        finally:
            result['wheel_path'] = getattr(v1_downloader, 'wheel_path', None)
    except CLIError:
        # NonDatadogPackage and NonCanonicalVersion: v1 would raise the same.
        raise


def _v2_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()

    parser.add_argument(
        'standard_distribution_name',
        type=str,
        help='Standard distribution name of the desired Datadog check, e.g. datadog-postgres.',
    )
    parser.add_argument(
        '--repository', type=str, default=V2_REPOSITORY_URL, help='HTTPS base URL of the v2 TUF repository.'
    )
    parser.add_argument('--version', type=str, default=None, help='Version to download (default: latest stable).')
    parser.add_argument(
        '--unsafe-disable-verification',
        action='store_true',
        help='Disable TUF verification and wheel digest checks; requires --version and downloads /wheels directly.',
    )
    parser.add_argument('-v', '--verbose', action='count', default=0)
    parser.add_argument('--v2', action='store_true', default=False)
    parser.add_argument('--result-file', help='Write a JSON summary of the download to this path.')

    # v1 compat flags accepted as no-ops so callers upgrading from v1 get a warning, not an error.
    parser.add_argument('--type', type=str, default=None, dest='ignored_type')
    parser.add_argument('--ignore-python-version', action='store_true', dest='ignored_ignore_python_version')
    parser.add_argument('--force', action='store_true', dest='ignored_force')

    return parser


def warn_v2_ignored_args(args: argparse.Namespace) -> None:
    if args.ignored_type is not None:
        sys.stderr.write('WARNING: --type is not applicable with --v2 and will be ignored.\n')
    if args.ignored_ignore_python_version:
        sys.stderr.write(
            'NOTE: --ignore-python-version is not applicable with --v2 (wheel selection happens at publish time).\n'
        )


def instantiate_v2_downloader() -> tuple[TUFPointerDownloader, str, str | None, argparse.Namespace]:
    args = _v2_parser().parse_args()

    if not args.standard_distribution_name.startswith('datadog-'):
        raise NonDatadogPackage(args.standard_distribution_name)

    if args.version and not __is_canonical(args.version):
        raise NonCanonicalVersion(args.version)

    remainder = min(args.verbose, 5) % 6
    level = (6 - remainder) * 10
    logging.basicConfig(format='%(levelname)-8s: %(message)s', level=level)

    downloader = TUFPointerDownloader(
        repository_url=args.repository,
        disable_verification=args.unsafe_disable_verification,
    )
    return downloader, args.standard_distribution_name, args.version, args


def run_v2_downloader(downloader: TUFPointerDownloader, name: str, version: str | None) -> None:
    wheel_path = downloader.download(name, version=version)
    print(wheel_path)  # pylint: disable=print-statement
