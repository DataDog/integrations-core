# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from ddev.cli.create._base_version import (
    BASE_CHANGELOG_URL,
    DEFAULT_BASE_PACKAGE_VERSION,
    PYPI_URL,
    get_base_package_version,
    latest_agent_base_version,
)

from .conftest import AGENT_BASE_VERSION, BASE_CHANGELOG, PYPI_BASE_VERSION


def make_app(repo: str, core_path: str | None = None) -> SimpleNamespace:
    warnings: list[str] = []
    return SimpleNamespace(
        repo=SimpleNamespace(full_name=repo),
        config=SimpleNamespace(repos={'core': core_path} if core_path else {}),
        display_warning=warnings.append,
        warnings=warnings,
    )


def write_core_changelog(root, version: str) -> str:
    changelog = root / 'datadog_checks_base' / 'CHANGELOG.md'
    changelog.parent.mkdir(parents=True)
    changelog.write_text(BASE_CHANGELOG.replace(AGENT_BASE_VERSION, version))
    return str(root)


def test_core_takes_latest_pypi_version():
    assert get_base_package_version(make_app('integrations-core')) == PYPI_BASE_VERSION


@pytest.mark.parametrize('repo', ['integrations-extras', 'marketplace', 'integrations-internal-core'])
def test_other_repos_take_latest_agent_shipped_version(repo, base_version_responses):
    base_version_responses[PYPI_URL] = AssertionError('PyPI must not be queried outside integrations-core')
    assert get_base_package_version(make_app(repo)) == AGENT_BASE_VERSION


def test_pypi_is_retried_once(base_version_responses, monkeypatch):
    calls: list[str] = []
    succeed = httpx.Response(200, json={'info': {'version': PYPI_BASE_VERSION}})

    def flaky_get(url: str, **kwargs) -> httpx.Response:
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ConnectError('down')
        succeed.request = httpx.Request('GET', url)
        return succeed

    monkeypatch.setattr(httpx, 'get', flaky_get)
    assert get_base_package_version(make_app('integrations-core')) == PYPI_BASE_VERSION
    assert calls == [PYPI_URL, PYPI_URL]


def test_core_falls_back_to_changelog_when_pypi_fails(base_version_responses):
    base_version_responses[PYPI_URL] = httpx.ConnectError('down')
    assert get_base_package_version(make_app('integrations-core')) == AGENT_BASE_VERSION


def test_falls_back_to_local_core_checkout(base_version_responses, tmp_path):
    base_version_responses[BASE_CHANGELOG_URL] = httpx.Response(500)
    app = make_app('integrations-extras', write_core_changelog(tmp_path, '38.9.0'))
    assert get_base_package_version(app) == '38.9.0'


def test_falls_back_to_default_with_warning(base_version_responses, tmp_path):
    base_version_responses[PYPI_URL] = httpx.ConnectError('down')
    base_version_responses[BASE_CHANGELOG_URL] = httpx.ConnectError('down')
    app = make_app('integrations-core', str(tmp_path))

    assert get_base_package_version(app) == DEFAULT_BASE_PACKAGE_VERSION
    assert len(app.warnings) == 1


def test_latest_agent_base_version_skips_releases_without_agent():
    changelog = (
        "## 38.11.0 / 2026-11-30\n\n## 38.10.0 / 2026-11-16 / Agent 7.86.0\n\n## 38.8.0 / 2026-10-27 / Agent 7.85.0\n"
    )
    assert latest_agent_base_version(changelog) == '38.10.0'


def test_latest_agent_base_version_without_agent_release():
    assert latest_agent_base_version('# CHANGELOG\n\n## 1.0.0 / 2026-01-01\n') is None
