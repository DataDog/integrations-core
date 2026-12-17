# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from binascii import unhexlify
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime
from re import compile
from threading import Event
from time import monotonic, time
from typing import TYPE_CHECKING, Any

import ibm_db
from cachetools import TLRUCache

from datadog_checks.base.utils.db.query_metrics import ObfuscationResult, obfuscate_statement
from datadog_checks.base.utils.db.utils import RateLimitingTTLCache, default_json_event_encoding
from datadog_checks.base.utils.serialization import json

from .connection import Db2Connection, Db2ConnectionError, get_sql_diagnostics
from .utils import OBFUSCATION_OPTIONS

if TYPE_CHECKING:
    from .config_models import InstanceConfig
    from .ibm_db2 import IbmDb2Check

MAX_PREDICATE_BYTES = 16 * 1024
MAX_PLAN_EVENT_BYTES = 1_000_000
MAX_PLAN_ATTEMPTS = 5
PLAN_CACHE_SIZE = 10_000
PLAN_INTERVAL = 900
PLAN_ERROR_CACHE_SIZE = 5_000
PLAN_ERROR_TTL = 86_400
PLAN_RETRY_INTERVAL = 300
METRIC_PREFIX = 'dd.ibm_db2.statement_metrics'
PLAN_ARGUMENT_TYPES = (
    'AGGMODE',
    'EARLYOUT',
    'JN INPUT',
    'OUTERJN',
    'SCANDIR',
    'PREFETCH',
    'MAXPAGES',
    'ROWLOCK',
    'TABLOCK',
    'TBISOLVL',
    'SORTKEY',
    'GROUPBYR',
    'UNIQUE',
    'NUMROWS',
    'SPILLED',
    'TQ TYPE',
    'TQSEND',
    'TQORIGIN',
    'TQDEGREE',
    'DEGREE',
    'SCANTYPE',
    'SPEED',
    'JUMPSCAN',
    'BITFLTR',
    'HASHTBSZ',
    'TEMPSIZE',
    'MAX CARD',
    'VOLATILE',
    'REOPT',
)

MAX_PLAN_ROWS = 1024
EXPLAIN_PROCEDURE = 'SYSPROC.EXPLAIN_FROM_SECTION'
EXPLAIN_CALL = compile(r'^CALL\s+SYSPROC\.EXPLAIN_FROM_SECTION\s*\(')
EXPLAIN_KEY = (
    'EXPLAIN_REQUESTER = ? AND EXPLAIN_TIME = ? AND SOURCE_NAME = ? AND SOURCE_SCHEMA = ? AND SOURCE_VERSION = ?'
)
SECTION_KEY = " AND EXPLAIN_LEVEL = 'S' AND STMTNO = ? AND SECTNO = ?"
ARGUMENT_FILTER = ', '.join(f"'{name}'" for name in PLAN_ARGUMENT_TYPES)
EXPLAIN_READS = {
    'operators': ('EXPLAIN_OPERATOR', 'OPERATOR_ID, OPERATOR_TYPE, TOTAL_COST, FIRST_ROW_COST', '', 'OPERATOR_ID'),
    'streams': (
        'EXPLAIN_STREAM',
        'SOURCE_TYPE, SOURCE_ID, TARGET_TYPE, TARGET_ID, OBJECT_SCHEMA, OBJECT_NAME, STREAM_COUNT',
        '',
        'STREAM_ID',
    ),
    'arguments': (
        'EXPLAIN_ARGUMENT',
        'OPERATOR_ID, ARGUMENT_TYPE, ARGUMENT_VALUE',
        f' AND ARGUMENT_TYPE IN ({ARGUMENT_FILTER})',
        'OPERATOR_ID, ARGUMENT_TYPE, ARGUMENT_VALUE',
    ),
    'predicates': (
        'EXPLAIN_PREDICATE',
        'OPERATOR_ID, HOW_APPLIED, RELOP_TYPE, FILTER_FACTOR, '
        f'CASE WHEN OCTET_LENGTH(PREDICATE_TEXT) <= {MAX_PREDICATE_BYTES} '
        f'THEN CAST(PREDICATE_TEXT AS VARCHAR({MAX_PREDICATE_BYTES} OCTETS)) END AS PREDICATE_TEXT',
        '',
        'OPERATOR_ID, PREDICATE_ID',
    ),
    'objects': (
        'EXPLAIN_OBJECT',
        'OBJECT_SCHEMA, OBJECT_NAME, OBJECT_TYPE, ROW_COUNT, STATISTICS_TIME',
        '',
        'OBJECT_SCHEMA, OBJECT_NAME, OBJECT_TYPE',
    ),
}
SETUP_SQLCODES = {-204, -206, -219, -220, -440, -551, -1184, -1773}


class PlanReadError(Exception):
    """Identify the failed routine or read without retaining the driver's message in logs."""

    def __init__(self, object_name: str, error: Exception | None = None):
        self.sqlcode, self.sqlstate = get_sql_diagnostics(error)
        self.object_name = object_name
        super().__init__(f'Db2 plan read failed at {object_name} (SQLCODE={self.sqlcode})')


class PlanTooLarge(Exception):
    """The explain rows exceed the reader's budget."""


class PlanReadStopped(Exception):
    """The plan job reached its deadline or was canceled."""


class ExecutionPlanCollector:
    def __init__(self, check: IbmDb2Check, config: InstanceConfig):
        self._check = check
        self._config = config
        self._connection = Db2Connection(
            check, config, autocommit=False, query_timeout=config.query_metrics.query_timeout
        )
        self._seen_plans = RateLimitingTTLCache(maxsize=PLAN_CACHE_SIZE, ttl=PLAN_INTERVAL, timer=monotonic)
        self._section_errors = TLRUCache(
            maxsize=PLAN_ERROR_CACHE_SIZE, ttu=lambda _, delay, now: now + delay, timer=monotonic
        )
        self._retry_setup_at = 0.0

    def collect(
        self,
        sections: Iterable[tuple[dict[str, Any], ObfuscationResult]],
        deadline: float,
        cancel_event: Event,
    ) -> None:
        if monotonic() < self._retry_setup_at:
            return

        def check_budget() -> None:
            if cancel_event.is_set():
                raise PlanReadStopped
            if monotonic() >= deadline:
                self._check.count(f'{METRIC_PREFIX}.deadline_exceeded', 1, **self._check.debug_stats_kwargs())
                raise PlanReadStopped

        attempted = set()
        submitted = 0
        try:
            for row, statement in sorted(sections, key=lambda candidate: candidate[0]['time'], reverse=True):
                check_budget()
                if len(attempted) >= MAX_PLAN_ATTEMPTS or len(self._seen_plans) >= self._seen_plans.maxsize:
                    break
                # The driver's callproc emits CALL without a leading SQL comment.
                if EXPLAIN_CALL.match(statement.obfuscated_query.lstrip().upper()):
                    continue
                planid = row['planid']
                if planid is None:
                    self._count_error('plan-no-planid')
                    continue
                signature = format(planid % 2**64, 'x')
                pair = (statement.query_signature, signature)
                section = (row['member'], row['executable_id'], row['insert_timestamp'])
                if pair in attempted or pair in self._seen_plans or section in self._section_errors:
                    continue
                attempted.add(pair)

                try:
                    definition = self._load_plan(row['executable_id'], row['member'], check_budget)
                    check_budget()
                    self._submit_plan(definition, row, statement, signature, check_budget)
                except PlanReadError as error:
                    code = error.sqlcode
                    self._count_error(f'load-plan-{code if code is not None else "unknown"}')
                    if self._handle_read_error(error):
                        break
                    self._section_errors[section] = (
                        PLAN_RETRY_INTERVAL if code in {-952, -911, -913} else PLAN_ERROR_TTL
                    )
                except PlanTooLarge:
                    self._count_error('plan-too-large')
                    self._section_errors[section] = PLAN_RETRY_INTERVAL
                except PlanReadStopped:
                    break
                except Exception:
                    self._count_error('load-plan-unknown')
                    self._section_errors[section] = PLAN_RETRY_INTERVAL
                else:
                    self._seen_plans.acquire(pair)
                    submitted += 1
        except PlanReadStopped:
            pass

        self._check.count(f'{METRIC_PREFIX}.plans_submitted.count', submitted, **self._check.debug_stats_kwargs())
        self._check.gauge(
            f'{METRIC_PREFIX}.seen_plans_cache.len', len(self._seen_plans), **self._check.debug_stats_kwargs()
        )

    def _load_plan(self, executable_id: str, member: int, check_budget: Callable[[], None]) -> dict[str, Any]:
        try:
            return read_section_plan(
                self._connection,
                unhexlify(executable_id),
                member,
                self._config.execution_plans.explain_schema,
                self._config.query_metrics.query_timeout,
                check_budget=check_budget,
            )
        except Db2ConnectionError as error:
            raise PlanReadError('connection', error) from None

    def _handle_read_error(self, error: PlanReadError) -> bool:
        """Return whether this failure should stop the current collection."""
        if error.sqlcode in SETUP_SQLCODES:
            self._retry_setup_at = monotonic() + PLAN_RETRY_INTERVAL
            if error.sqlcode == -1773:
                self._check.log.warning(
                    'Db2 execution plans are unavailable on a read-enabled HADR standby (SQLCODE=%s at %s). '
                    'Retrying in 5 minutes.',
                    error.sqlcode,
                    error.object_name,
                )
            else:
                self._check.log.warning(
                    'Db2 execution plan setup failed (SQLCODE=%s at %s). Verify EXECUTE on %s and '
                    'the explain table definitions and grants in %s. Retrying in 5 minutes.',
                    error.sqlcode,
                    error.object_name,
                    EXPLAIN_PROCEDURE,
                    self._config.execution_plans.explain_schema or "the monitoring user's schema or SYSTOOLS",
                )
            return True
        if error.object_name in ('connection', 'ROLLBACK') or (error.sqlstate and error.sqlstate.startswith('08')):
            self._connection.close()
            return True
        return False

    def _submit_plan(
        self,
        definition: dict[str, Any],
        row: dict[str, Any],
        statement: ObfuscationResult,
        signature: str,
        check_budget: Callable[[], None],
    ) -> None:
        event = {
            'host': self._check.reported_hostname,
            'database_instance': self._check.database_identifier,
            'ddagentversion': self._check.agent_version,
            'ddsource': 'ibm_db2',
            'ddtags': ','.join(self._check.tag_manager.get_tags(include_internal=False)),
            'timestamp': time() * 1000,
            'dbm_type': 'plan',
            'cloud_metadata': self._check.cloud_metadata,
            'ibm_db2_version': self._check.dbms_version,
            'service': self._config.service,
            'db': {
                'instance': self._config.db,
                'plan': {'definition': definition, 'signature': signature, 'collection_errors': None},
                'query_signature': statement.query_signature,
                'statement': statement.obfuscated_query,
                'metadata': {'tables': statement.tables, 'commands': statement.commands, 'comments': []},
            },
            'ibm_db2': {'member': row['member'], 'executable_id': row['executable_id'], 'planid': row['planid']},
        }
        payload = json.dumps(event, default=default_json_event_encoding)
        if len(payload.encode('utf-8') if isinstance(payload, str) else payload) > MAX_PLAN_EVENT_BYTES:
            raise PlanTooLarge
        check_budget()
        self._check.database_monitoring_query_sample(payload)

    def _count_error(self, reason: str) -> None:
        self._check.count(f'{METRIC_PREFIX}.error', 1, **self._check.debug_stats_kwargs(tags=[f'error:{reason}']))

    def close(self) -> None:
        self._connection.close()


def read_section_plan(
    plan_connection: Db2Connection,
    executable_id: bytes,
    member: int,
    explain_schema: str | None,
    query_timeout: int,
    *,
    check_budget: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """Read an explain request on a dedicated connection, then roll back before building the plan."""
    check_budget()
    connection = plan_connection.ensure_connected()
    if ibm_db.autocommit(connection) != ibm_db.SQL_AUTOCOMMIT_OFF:
        raise ValueError('Db2 section explain requires autocommit to be off')
    remaining_rows = MAX_PLAN_ROWS

    def read(table: str, columns: str, where: str, params: tuple, order_by: str = '') -> list[dict[str, Any]]:
        nonlocal remaining_rows
        check_budget()
        rows = _read_explain_rows(
            connection, schema, table, columns, where, params, query_timeout, remaining_rows, order_by=order_by
        )
        remaining_rows -= len(rows)
        return rows

    try:
        check_budget()
        schema, key = _explain_section(connection, executable_id, member, explain_schema)
        schema = '"' + schema.replace('"', '""') + '"'
        (instance,) = read('EXPLAIN_INSTANCE', 'QUERYOPT, ISOLATION', EXPLAIN_KEY, key)
        (statement,) = read(
            'EXPLAIN_STATEMENT',
            'EXPLAIN_LEVEL, STMTNO, SECTNO, TOTAL_COST',
            EXPLAIN_KEY + " AND EXPLAIN_LEVEL = 'S'",
            key,
        )
        section = (*key, statement['stmtno'], statement['sectno'])
        plan_rows = {
            name: read(table, columns, EXPLAIN_KEY + SECTION_KEY + suffix, section, order_by)
            for name, (table, columns, suffix, order_by) in EXPLAIN_READS.items()
        }
    finally:
        try:
            if not ibm_db.rollback(connection):
                raise ValueError('Db2 rollback returned false')
        except Exception as error:
            plan_connection.close()
            raise PlanReadError('ROLLBACK', error) from None

    check_budget()
    return build_plan_definition(instance, statement, **plan_rows)


def _explain_section(
    connection: Any, executable_id: bytes, member: int, explain_schema: str | None
) -> tuple[str, tuple]:
    try:
        # An empty schema is equivalent to NULL in Db2 and supplies a buffer for the INOUT parameter.
        result = ibm_db.callproc(
            connection,
            EXPLAIN_PROCEDURE,
            (executable_id, 'M', None, member, explain_schema or '', '', datetime(2000, 1, 1), '', '', ''),
        )
        cursor, _, _, _, _, schema, *key = result
        ibm_db.free_stmt(cursor)
        if not schema or any(value is None for value in key):
            raise ValueError('Db2 did not return a complete explain key')
    except Exception as error:
        raise PlanReadError(EXPLAIN_PROCEDURE, error) from None
    return schema, tuple(key)


def _read_explain_rows(
    connection: Any,
    schema: str,
    table: str,
    columns: str,
    where: str,
    params: tuple,
    query_timeout: int,
    max_rows: int,
    *,
    order_by: str = '',
) -> list[dict[str, Any]]:
    object_name = f'{schema}.{table}'
    sql = f'/* DDIGNORE */ SELECT {columns} FROM {object_name} WHERE {where}'
    if order_by:
        sql += f' ORDER BY {order_by}'
    # Keep SQL text stable as the remaining budget changes between requests.
    sql += f' FETCH FIRST {MAX_PLAN_ROWS + 1} ROWS ONLY'
    try:
        cursor = ibm_db.prepare(connection, sql, {ibm_db.SQL_ATTR_QUERY_TIMEOUT: query_timeout})
        try:
            ibm_db.execute(cursor, params)
            rows = []
            while (row := ibm_db.fetch_assoc(cursor)) is not False:
                rows.append(row)
                if len(rows) > max_rows:
                    break
        finally:
            ibm_db.free_stmt(cursor)
    except Exception as error:
        raise PlanReadError(object_name, error) from None
    if len(rows) > max_rows:
        raise PlanTooLarge
    return rows


def build_plan_definition(
    instance: dict[str, Any],
    statement: dict[str, Any],
    operators: list[dict[str, Any]],
    streams: list[dict[str, Any]],
    arguments: list[dict[str, Any]],
    predicates: list[dict[str, Any]],
    objects: list[dict[str, Any]],
) -> dict[str, Any]:
    """Project the explain tables onto the plan event schema and obfuscate all predicate text."""
    operators_by_id = {
        row['operator_id']: {
            **_fields(row, 'operator_id', 'total_cost', 'first_row_cost'),
            'operator_type': row['operator_type'].rstrip(),
            'inputs': [],
            'arguments': [],
            'predicates': [],
        }
        for row in operators
    }
    output_counts = defaultdict(list)
    for stream in streams:
        count = stream['stream_count']
        source_type = stream['source_type'].strip()
        if source_type == 'O':
            output_counts[stream['source_id']].append(count)
        if stream['target_type'].strip() == 'O' and stream['target_id'] in operators_by_id:
            edge = {'source_type': source_type, 'stream_count': count}
            if source_type == 'O':
                edge.update(_fields(stream, 'source_id'))
            else:
                edge.update(_fields(stream, 'object_schema', 'object_name'))
            operators_by_id[stream['target_id']]['inputs'].append(edge)

    for operator_id, operator in operators_by_id.items():
        counts = output_counts[operator_id]
        operator['stream_count'] = counts[0] if len(counts) == 1 else None

    for row in arguments:
        argument_type = row['argument_type'].rstrip()
        if argument_type in PLAN_ARGUMENT_TYPES and row['operator_id'] in operators_by_id:
            operators_by_id[row['operator_id']]['arguments'].append(
                {'argument_type': argument_type, 'argument_value': row['argument_value']}
            )

    for row in predicates:
        operator = operators_by_id.get(row['operator_id'])
        if operator is None:
            continue
        predicate = _fields(row, 'how_applied', 'relop_type', 'filter_factor')
        text = row['predicate_text']
        if text and len(text.encode('utf-8')) <= MAX_PREDICATE_BYTES:
            try:
                obfuscated = obfuscate_statement(text, OBFUSCATION_OPTIONS)
            except Exception:
                # A malformed response must not send the input or expose it through logs.
                obfuscated = None
            if obfuscated and obfuscated.obfuscated_query:
                predicate['predicate_text'] = obfuscated.obfuscated_query
        operator['predicates'].append(predicate)

    return {
        **_fields(instance, 'queryopt', 'isolation'),
        **_fields(statement, 'explain_level', 'total_cost'),
        'operators': list(operators_by_id.values()),
        'objects': [
            _fields(row, 'object_schema', 'object_name', 'object_type', 'row_count', 'statistics_time')
            for row in objects
        ],
    }


def _fields(row: dict[str, Any], *names: str) -> dict[str, Any]:
    return {name: row[name] for name in names}
