# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from ddev.cli.create._base_version import (
    BASE_CHANGELOG_URL,
    BASE_PACKAGE_TYPES,
    PYPI_URL,
    base_version_error,
    creates_core_integration,
    get_base_package_version,
    latest_agent_base_version,
)
from ddev.cli.create._scaffold import TEMPLATES_ROOT
from ddev.utils.fs import Path

from .helpers import AGENT_BASE_VERSION, PYPI_BASE_VERSION


def make_app(repo: str, path: Path) -> SimpleNamespace:
    return SimpleNamespace(repo=SimpleNamespace(name=repo, path=path))


def test_creates_core_integration_inside_the_core_checkout(tmp_path):
    app = make_app('core', Path(tmp_path))
    assert creates_core_integration(app, Path(tmp_path))
    assert creates_core_integration(app, Path(tmp_path) / 'subdir')


def test_creates_core_integration_outside_the_core_checkout(tmp_path):
    app = make_app('core', Path(tmp_path) / 'integrations-core')
    assert not creates_core_integration(app, Path(tmp_path) / 'marketplace')


@pytest.mark.parametrize('repo', ['extras', 'marketplace', 'internal', 'local'])
def test_creates_core_integration_in_other_repos(repo, tmp_path):
    assert not creates_core_integration(make_app(repo, Path(tmp_path)), Path(tmp_path))


def test_core_takes_latest_pypi_version():
    assert get_base_package_version(core=True) == PYPI_BASE_VERSION


def test_non_core_takes_latest_agent_shipped_version(base_version_responses):
    base_version_responses[PYPI_URL] = AssertionError('PyPI must only be queried for core integrations')
    assert get_base_package_version(core=False) == AGENT_BASE_VERSION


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
    assert get_base_package_version(core=True) == PYPI_BASE_VERSION
    assert calls == [PYPI_URL, PYPI_URL]


def test_core_falls_back_to_changelog_when_pypi_fails(base_version_responses):
    base_version_responses[PYPI_URL] = httpx.ConnectError('down')
    assert get_base_package_version(core=True) == AGENT_BASE_VERSION


def test_returns_none_when_no_source_answers(base_version_responses):
    base_version_responses[PYPI_URL] = httpx.ConnectError('down')
    base_version_responses[BASE_CHANGELOG_URL] = httpx.ConnectError('down')

    assert get_base_package_version(core=True) is None


@pytest.mark.parametrize('core, urls', [(True, [PYPI_URL, BASE_CHANGELOG_URL]), (False, [BASE_CHANGELOG_URL])])
def test_base_version_error_names_the_urls_tried(core, urls):
    message = base_version_error(core)
    assert all(url in message for url in urls)
    assert (PYPI_URL in message) is core


def test_latest_agent_base_version_skips_releases_without_agent():
    changelog = (
        "## 38.11.0 / 2026-11-30\n\n## 38.10.0 / 2026-11-16 / Agent 7.86.0\n\n## 38.8.0 / 2026-10-27 / Agent 7.85.0\n"
    )
    assert latest_agent_base_version(changelog) == '38.10.0'


def test_latest_agent_base_version_without_agent_release():
    assert latest_agent_base_version('# CHANGELOG\n\n## 1.0.0 / 2026-01-01\n') is None


def test_base_package_types_match_templates_using_the_placeholder():
    types_using_placeholder = {
        template_dir.name
        for template_dir in TEMPLATES_ROOT.iterdir()
        if template_dir.is_dir()
        and any(
            '{base_package_version}' in path.read_text()
            for path in template_dir.rglob('*')
            if path.is_file() and path.suffix != '.png'
        )
    }
    assert types_using_placeholder == BASE_PACKAGE_TYPES
