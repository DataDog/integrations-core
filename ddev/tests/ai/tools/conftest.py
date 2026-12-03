# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import pytest

from ddev.ai.tools.shell import grep


@pytest.fixture
def grep_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grep, "_ripgrep_path", lambda: None)
