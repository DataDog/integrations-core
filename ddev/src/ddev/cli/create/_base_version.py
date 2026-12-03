# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Resolve the minimum `datadog-checks-base` version that new integrations require.

Core integrations ship with the next Agent, so they take the latest release on PyPI. Integrations
from any other repository are installed on Agents that are already out, so they take the newest
version that shipped with an Agent, read from the `datadog_checks_base` changelog on GitHub.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from ddev.cli.application import Application
    from ddev.utils.fs import Path

PYPI_URL = 'https://pypi.org/pypi/datadog-checks-base/json'
BASE_CHANGELOG_URL = (
    'https://raw.githubusercontent.com/DataDog/integrations-core/master/datadog_checks_base/CHANGELOG.md'
)
BASE_PACKAGE_TYPES = frozenset({'check', 'check_only', 'jmx', 'logs'})
FETCH_ATTEMPTS = 2
FETCH_TIMEOUT = 10
AGENT_RELEASE_HEADER = re.compile(r'^## (\d+\.\d+\.\d+) / [^/\n]+ / Agent \d', re.MULTILINE)


def creates_core_integration(app: Application, target_root: Path) -> bool:
    """Whether the integration is written into the configured integrations-core checkout."""
    return app.repo.name == 'core' and target_root.resolve().is_relative_to(app.repo.path.resolve())


def get_base_package_version(core: bool) -> str | None:
    """Return the `datadog-checks-base` floor, or None when no source can be reached."""
    sources: list[Callable[[], str | None]] = [agent_base_version_from_github]
    if core:
        sources.insert(0, latest_base_version_from_pypi)

    return next(filter(None, (source() for source in sources)), None)


def base_version_error(core: bool) -> str:
    urls = [PYPI_URL, BASE_CHANGELOG_URL] if core else [BASE_CHANGELOG_URL]
    tried = ' and '.join(urls)
    return (
        'Could not determine the `datadog-checks-base` version for the new integration. '
        f'Check that you can reach {tried}, then try again.'
    )


def latest_agent_base_version(changelog: str) -> str | None:
    """Return the newest version in a `datadog_checks_base` changelog that shipped with an Agent."""
    match = AGENT_RELEASE_HEADER.search(changelog)
    return match.group(1) if match else None


def latest_base_version_from_pypi() -> str | None:
    response = fetch(PYPI_URL)
    if response is None:
        return None
    try:
        return response.json()['info']['version']
    except (ValueError, KeyError, TypeError):
        return None


def agent_base_version_from_github() -> str | None:
    response = fetch(BASE_CHANGELOG_URL)
    return latest_agent_base_version(response.text) if response is not None else None


def fetch(url: str) -> httpx.Response | None:
    import httpx
    import stamina

    @stamina.retry(on=httpx.HTTPError, attempts=FETCH_ATTEMPTS, timeout=None)
    def get() -> httpx.Response:
        response = httpx.get(url, follow_redirects=True, timeout=FETCH_TIMEOUT)
        response.raise_for_status()
        return response

    try:
        return get()
    except httpx.HTTPError:
        return None
