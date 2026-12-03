# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Resolve the minimum `datadog-checks-base` version that new integrations require.

Core integrations ship with the next Agent, so they take the latest release on PyPI. Integrations
from any other repository are installed on Agents that are already out, so they take the newest
version that shipped with an Agent, read from the `datadog_checks_base` changelog.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ddev.utils.fs import Path

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from ddev.cli.application import Application

PYPI_URL = 'https://pypi.org/pypi/datadog-checks-base/json'
BASE_CHANGELOG_URL = (
    'https://raw.githubusercontent.com/DataDog/integrations-core/master/datadog_checks_base/CHANGELOG.md'
)
BASE_CHANGELOG_PATH = ('datadog_checks_base', 'CHANGELOG.md')
CORE_REPO = 'integrations-core'
DEFAULT_BASE_PACKAGE_VERSION = '38.10.0'
FETCH_ATTEMPTS = 2
FETCH_TIMEOUT = 10
AGENT_RELEASE_HEADER = re.compile(r'^## (\d+\.\d+\.\d+) / [^/\n]+ / Agent \d', re.MULTILINE)


def get_base_package_version(app: Application) -> str:
    """Return the `datadog-checks-base` floor for an integration created in the current repository."""
    sources: list[Callable[[Application], str | None]] = [
        agent_base_version_from_github,
        agent_base_version_from_core_checkout,
    ]
    if app.repo.full_name == CORE_REPO:
        sources.insert(0, latest_base_version_from_pypi)

    for source in sources:
        if version := source(app):
            return version

    app.display_warning(f'Could not determine the `datadog-checks-base` version, using {DEFAULT_BASE_PACKAGE_VERSION}.')
    return DEFAULT_BASE_PACKAGE_VERSION


def latest_agent_base_version(changelog: str) -> str | None:
    """Return the newest version in a `datadog_checks_base` changelog that shipped with an Agent."""
    match = AGENT_RELEASE_HEADER.search(changelog)
    return match.group(1) if match else None


def latest_base_version_from_pypi(app: Application) -> str | None:
    response = fetch(PYPI_URL)
    if response is None:
        return None
    try:
        return response.json()['info']['version']
    except (ValueError, KeyError, TypeError):
        return None


def agent_base_version_from_github(app: Application) -> str | None:
    response = fetch(BASE_CHANGELOG_URL)
    return latest_agent_base_version(response.text) if response is not None else None


def agent_base_version_from_core_checkout(app: Application) -> str | None:
    core_path = app.config.repos.get('core')
    if not core_path:
        return None
    try:
        changelog = Path(core_path).expand().joinpath(*BASE_CHANGELOG_PATH).read_text()
    except OSError:
        return None
    return latest_agent_base_version(changelog)


def fetch(url: str) -> httpx.Response | None:
    import httpx

    for _ in range(FETCH_ATTEMPTS):
        try:
            response = httpx.get(url, follow_redirects=True, timeout=FETCH_TIMEOUT)
            response.raise_for_status()
        except httpx.HTTPError:
            continue
        return response

    return None
