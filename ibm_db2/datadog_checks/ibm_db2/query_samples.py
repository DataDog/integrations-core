# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from operator import attrgetter, itemgetter
from time import time
from typing import TYPE_CHECKING, Any

from datadog_checks.base.utils.db.utils import DBMAsyncJob, default_json_event_encoding
from datadog_checks.base.utils.serialization import json
from datadog_checks.base.utils.tracking import tracked_method

from .activity import LOCK_WAIT_MAX_ROWS, ActivityWaitReader, normalize_activity, normalize_idle_blocker, read_activity
from .connection import Db2Connection, Db2ConnectionError

if TYPE_CHECKING:
    from .config_models import InstanceConfig
    from .ibm_db2 import IbmDb2Check

# Matches METRICS_PAYLOAD_MAX_BYTES in query_metrics.py.
ACTIVITY_PAYLOAD_MAX_BYTES = 20_000_000
_waiting_statement = itemgetter('req_member', 'req_application_handle', 'req_executable_id')


def _json_size(value: dict) -> int:
    encoded = json.dumps(value, default=default_json_event_encoding)
    return len(encoded.encode('utf-8') if isinstance(encoded, str) else encoded)


def _activity_identity(row: dict[str, Any]) -> tuple[int | None, int | None, int | None, int | None]:
    return row.get('member'), row.get('application_handle'), row.get('uow_id'), row.get('activity_id')


def _statement_identity(row: dict[str, Any]) -> tuple[int | None, int | None, bytes | None]:
    return row.get('member'), row.get('application_handle'), row.get('executable_id')


class QuerySamplesCollector(DBMAsyncJob):
    def __init__(self, check: IbmDb2Check, config: InstanceConfig):
        super().__init__(
            check,
            config_host=config.host,
            min_collection_interval=config.min_collection_interval,
            enabled=config.query_activity.enabled,
            rate_limit=1 / config.query_activity.collection_interval,
            expected_db_exceptions=(Db2ConnectionError,),
            dbms=check.dbms,
            job_name='query-activity',
            features=['query_activity'],
        )
        self._config = config
        self._connection = Db2Connection(check, config)
        self._wait_reader = ActivityWaitReader(check)

    def _observations(
        self, connection: Any, rows: list[dict[str, Any]], stats: dict[str, int]
    ) -> Iterator[dict[str, Any]]:
        if not rows:
            return
        agent_events = {_activity_identity(row): row for row in self._wait_reader.read_agent_events(connection)}
        lock_waits = self._wait_reader.read_lock_waits(connection)
        stats['lock_wait_row_limit'] = int(len(lock_waits) > LOCK_WAIT_MAX_ROWS)
        lock_waits = lock_waits[:LOCK_WAIT_MAX_ROWS]
        stats['lock_waits'] = len(lock_waits)
        waits_by_statement = defaultdict(list)
        for wait in lock_waits:
            waits_by_statement[_waiting_statement(wait)].append(wait)

        statement_counts = Counter(_statement_identity(row) for row in rows)
        holders = set()
        for row in rows:
            key = _statement_identity(row)
            agent = agent_events.get(_activity_identity(row))
            # A coordinator can disambiguate concurrent executions of the same cached statement.
            waits = waits_by_statement.get(key, ()) if agent is not None or statement_counts[key] == 1 else ()
            normalized = normalize_activity(row, self._config.db, agent, waits)
            if normalized is None:
                stats['normalization_dropped'] += 1
                continue
            holders.update(normalized.get('blocking_application_handles', ()))
            yield normalized

        holders.difference_update(row.get('application_handle') for row in rows)
        if not holders:
            return
        idle_blockers = self._wait_reader.read_idle_blockers(connection, holders)
        for row in sorted(idle_blockers, key=itemgetter('application_handle')):
            if (normalized := normalize_idle_blocker(row, self._config.db)) is not None:
                yield normalized

    @tracked_method(agent_check_getter=attrgetter('_check'))
    def run_job(self) -> None:
        try:
            connection = self._connection.ensure_connected()
        except Db2ConnectionError as error:
            self._check.health.submit_exception_health_event(error, data={'job_name': 'query-activity'})
            raise
        rows, stats = read_activity(connection)
        observations = []
        payload = {
            'ddsource': 'ibm_db2',
            'dbm_type': 'activity',
            'host': self._check.reported_hostname,
            'database_instance': self._check.database_identifier,
            'ddagentversion': self._check.agent_version,
            'ibm_db2_version': self._check.dbms_version,
            'timestamp': time() * 1000,
            'collection_interval': self._config.query_activity.collection_interval,
            'ddtags': self._check.tag_manager.get_tags(include_internal=False),
            'service': self._config.service,
            'ibm_db2_activity': observations,
        }
        size = _json_size(payload)
        stats.update(
            normalization_dropped=0,
            payload_limit=0,
            lock_waits=0,
            lock_wait_row_limit=0,
            blocked_rows=0,
            idle_blockers=0,
        )
        for normalized in self._observations(connection, rows, stats):
            next_size = size + _json_size(normalized) + (2 if observations else 0)
            if next_size > ACTIVITY_PAYLOAD_MAX_BYTES:
                stats['payload_limit'] = 1
                break
            size = next_size
            observations.append(normalized)
        handles = {row['application_handle'] for row in observations}
        for row in observations:
            if 'activity_id' not in row:
                stats['idle_blockers'] += 1
            if 'blocking_application_handles' in row:
                stats['blocked_rows'] += 1
                # The blocker may have disconnected, moved on, or fallen outside the snapshot limits.
                row['blocking_application_handles'] = [h for h in row['blocking_application_handles'] if h in handles]
        for name, value in stats.items():
            self._check.gauge(f'dd.ibm_db2.query_activity.{name}', value, **self._check.debug_stats_kwargs())
        self._check.database_monitoring_query_activity(json.dumps(payload, default=default_json_event_encoding))

    def shutdown(self) -> None:
        self._connection.close()
