# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from shutil import which

import pytest

from ddev.ai.tools.shell import grep


@pytest.fixture(params=["grep", "rg"])
def grep_backend(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    rg = which("rg") if request.param == "rg" else None
    if request.param == "rg" and rg is None:
        pytest.skip("ripgrep is not installed")
    monkeypatch.setattr(grep, "_ripgrep_path", lambda: rg)
