# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import httpx
import pytest

from ddev.cli.create import _base_version
from ddev.repo.core import Repository

PYPI_BASE_VERSION = '38.11.0'
AGENT_BASE_VERSION = '38.10.0'
BASE_CHANGELOG = f"""\
# CHANGELOG - datadog_checks_base

<!-- towncrier release notes start -->

## {AGENT_BASE_VERSION} / 2026-11-16 / Agent 7.86.0

***Added***:

* Something.

## 38.8.0 / 2026-10-27 / Agent 7.85.0
"""


@pytest.fixture(autouse=True)
def base_version_responses(monkeypatch) -> dict[str, httpx.Response | Exception]:
    """Serve the PyPI and GitHub base version lookups; tests edit the mapping to simulate failures."""
    responses: dict[str, httpx.Response | Exception] = {
        _base_version.PYPI_URL: httpx.Response(200, json={'info': {'version': PYPI_BASE_VERSION}}),
        _base_version.BASE_CHANGELOG_URL: httpx.Response(200, text=BASE_CHANGELOG),
    }

    def fake_get(url: str, **kwargs) -> httpx.Response:
        response = responses[url]
        if isinstance(response, Exception):
            raise response
        response.request = httpx.Request('GET', url)
        return response

    monkeypatch.setattr(httpx, 'get', fake_get)
    return responses


@pytest.fixture
def empty_repo(tmp_path_factory, config_file):
    """A clean repo on disk with no integrations, ready for `ddev create` to scaffold into."""
    repo_path = tmp_path_factory.mktemp('integrations-core')
    repo = Repository('integrations-core', str(repo_path))

    config_file.model.repos['core'] = str(repo.path)
    config_file.save()

    return repo


@pytest.fixture
def fail_on_second_write(monkeypatch):
    """Make `TemplateFile.write` raise `PermissionError` on its second invocation per test.

    Lets a test exercise the partial-write failure path without depending on a real
    filesystem permission flip mid-scaffold.
    """
    from ddev.cli.create import _scaffold as scaffold_module

    original_write = scaffold_module.TemplateFile.write
    call_count = {'n': 0}

    def flaky_write(self):
        call_count['n'] += 1
        if call_count['n'] == 2:
            raise PermissionError(13, 'simulated mid-write failure')
        return original_write(self)

    monkeypatch.setattr(scaffold_module.TemplateFile, 'write', flaky_write)
