# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from .common import BASE_INSTANCE


@pytest.fixture
def instance() -> dict[str, Any]:
    return deepcopy(BASE_INSTANCE)
