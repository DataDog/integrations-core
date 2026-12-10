# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""
Dogbase health event reporting.

Provides health event submission for DBM monitoring, including:
- Configuration validation results
- Query collection errors
- Connection issues
"""

from __future__ import annotations

import time
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datadog_checks.dogbase import DogbaseCheck

try:
    import datadog_agent  # type: ignore
except ImportError:
    from datadog_checks.base.stubs import datadog_agent

from datadog_checks.base.utils.db.health import Health, HealthEvent, HealthStatus
from datadog_checks.base.utils.db.utils import default_json_event_encoding
from datadog_checks.base.utils.serialization import json


class DogbaseHealthEvent(Enum):
    """
    Enum representing Dogbase-specific health events.
    """

    QUERY_LOG_ERROR = 'query_log_error'
    CONNECTION_ERROR = 'connection_error'


def _encode_health_value(obj):
    if isinstance(obj, Enum):
        return obj.value
    return default_json_event_encoding(obj)


class DogbaseHealth(Health):
    """
    Dogbase-specific health event handler.

    Extends the base Health class to include Dogbase-specific metadata
    in health events (database_instance, ddagenthostname, etc.) and ensures
    Enum fields serialize cleanly under both orjson and stdlib json.
    """

    def __init__(self, check: DogbaseCheck):
        super().__init__(check)
        self.check = check

    def submit_health_event(
        self,
        name: HealthEvent | DogbaseHealthEvent,
        status: HealthStatus,
        tags: list[str] | None = None,
        data: dict | None = None,
        cooldown_time: int | None = None,
        cooldown_values: list[str] | None = None,
        **kwargs,
    ):
        category = self.check.__NAMESPACE__ or self.check.__class__.__name__.lower()
        name_val = name.value if isinstance(name, Enum) else str(name)
        status_val = status.value if isinstance(status, Enum) else str(status)
        if cooldown_time:
            cooldown_key = "|".join([category, name_val, status_val])
            if cooldown_values:
                cooldown_key = "|".join([cooldown_key, "|".join(str(v) for v in cooldown_values)])
            with self._cache_lock:
                if self._ttl_cache.get(cooldown_key, None):
                    return
                self._ttl_cache[cooldown_key] = cooldown_time

        payload_tags = (self.check.tags if hasattr(self.check, 'tags') else []) + (tags or [])
        payload_data = {
            "database_instance": (
                self.check.database_identifier if hasattr(self.check, 'database_identifier') else None
            ),
            "ddagenthostname": self.check.agent_hostname if hasattr(self.check, 'agent_hostname') else None,
            **(data or {}),
        }
        self.check.event_platform_event(
            json.dumps(
                {
                    'timestamp': time.time() * 1000,
                    'version': 1,
                    'check_id': self.check.check_id,
                    'category': category,
                    'name': name_val,
                    'status': status_val,
                    'tags': payload_tags,
                    'ddagentversion': datadog_agent.get_version(),
                    'ddagenthostname': datadog_agent.get_hostname(),
                    'data': payload_data,
                },
                default=_encode_health_value,
            ),
            "dbm-health",
        )


__all__ = ['DogbaseHealth', 'DogbaseHealthEvent', 'HealthEvent', 'HealthStatus']
