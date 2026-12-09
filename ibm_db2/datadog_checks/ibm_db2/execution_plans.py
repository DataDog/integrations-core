# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from binascii import unhexlify
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from operator import attrgetter
from re import compile
from threading import Event
from time import monotonic, time
from typing import TYPE_CHECKING, Any

import ibm_db
from cachetools import TTLCache

from datadog_checks.base import to_native_string
from datadog_checks.base.agent import datadog_agent
from datadog_checks.base.utils.db.query_metrics import ObfuscationResult, obfuscate_statement
from datadog_checks.base.utils.db.utils import RateLimitingTTLCache, default_json_event_encoding
from datadog_checks.base.utils.serialization import json
from datadog_checks.base.utils.tracking import tracked_method

from .connection import Db2Connection, Db2ConnectionError
from .utils import OBFUSCATION_OPTIONS

if TYPE_CHECKING:
    from .config_models import InstanceConfig
    from .ibm_db2 import IbmDb2Check

MAX_PREDICATE_BYTES = 16 * 1024
MAX_PLAN_EVENT_BYTES = 1_000_000
PLAN_CACHE_SIZE = 10_000
PLAN_INTERVAL = 900
PLAN_ERROR_CACHE_SIZE = 5_000
PLAN_ERROR_TTL = 86_400
PLAN_SETUP_RETRY_INTERVAL = 300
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
SQLCODE_PATTERN = compile(r'\bSQLCODE\s*=\s*(-?\d+)')
SQLSTATE_PATTERN = compile(r'\bSQLSTATE\s*=\s*([0-9A-Z]{5})')
SETUP_SQLCODES = {-204, -219, -440, -551, -1773}


class PlanReadError(Exception):
    """Identify the failed routine or read without retaining the driver's message in logs."""

    def __init__(self, object_name: str, error: Exception | None = None):
        message = str(error) if error is not None else ''
        code = SQLCODE_PATTERN.search(message)
        state = SQLSTATE_PATTERN.search(message)
        self.sqlcode = int(code[1]) if code else None
        self.sqlstate = state[1] if state else None
        self.object_name = object_name
        super().__init__(f'Db2 plan read failed at {object_name} (SQLCODE={self.sqlcode})')


class ExecutionPlanCollector:
    def __init__(self, check: IbmDb2Check, config: InstanceConfig):
        self._check = check
        self._config = config
        self._connection = Db2Connection(
            check, config, autocommit=False, query_timeout=config.query_metrics.query_timeout
        )
        self._seen_plans = RateLimitingTTLCache(maxsize=PLAN_CACHE_SIZE, ttl=PLAN_INTERVAL, timer=monotonic)
        self._section_errors = TTLCache(maxsize=PLAN_ERROR_CACHE_SIZE, ttl=PLAN_ERROR_TTL, timer=monotonic)
        self._retry_setup_at = 0.0
        self._agent_obfuscates_plans = agent_supports_db2_plans()
        check.log.debug('Agent plan obfuscator supports Db2: %s', self._agent_obfuscates_plans)

    def collect(
        self,
        sections: Iterable[tuple[dict[str, Any], ObfuscationResult]],
        deadline: float,
        cancel_event: Event,
    ) -> None:
        if monotonic() < self._retry_setup_at:
            return

        attempted = set()
        submitted = 0
        for row, statement in sorted(sections, key=lambda candidate: candidate[0]['time'], reverse=True):
            if cancel_event.is_set():
                break
            if monotonic() >= deadline:
                self._check.count(f'{METRIC_PREFIX}.deadline_exceeded', 1, **self._check.debug_stats_kwargs())
                break
            if len(self._seen_plans) >= self._seen_plans.maxsize:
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

            definition = self._load_plan(row['executable_id'], row['member'])
            if isinstance(definition, PlanReadError):
                self._count_error(f'load-plan-{definition.sqlcode if definition.sqlcode is not None else "unknown"}')
                if self._handle_read_error(definition):
                    break
                self._section_errors[section] = True
                continue

            if cancel_event.is_set():
                break
            if self._submit_plan(definition, row, statement, signature):
                self._seen_plans.acquire(pair)
                submitted += 1

        self._check.count(f'{METRIC_PREFIX}.plans_submitted.count', submitted, **self._check.debug_stats_kwargs())
        self._check.gauge(
            f'{METRIC_PREFIX}.seen_plans_cache.len', len(self._seen_plans), **self._check.debug_stats_kwargs()
        )

    @tracked_method(agent_check_getter=attrgetter('_check'))
    def _load_plan(self, executable_id: str, member: int) -> dict[str, Any] | PlanReadError:
        try:
            return read_section_plan(
                self._connection,
                unhexlify(executable_id),
                member,
                self._config.execution_plans.explain_schema,
                self._config.query_metrics.query_timeout,
            )
        except PlanReadError as error:
            return error
        except Db2ConnectionError as error:
            return PlanReadError('connection', error)
        except Exception as error:
            return PlanReadError(EXPLAIN_PROCEDURE, error)

    def _handle_read_error(self, error: PlanReadError) -> bool:
        """Return whether this failure should stop the current collection."""
        if error.sqlcode in SETUP_SQLCODES:
            self._retry_setup_at = monotonic() + PLAN_SETUP_RETRY_INTERVAL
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
                    'INSERT and SELECT on the explain tables in %s. Retrying in 5 minutes.',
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
        self, definition: dict[str, Any], row: dict[str, Any], statement: ObfuscationResult, signature: str
    ) -> bool:
        try:
            if self._agent_obfuscates_plans:
                plan = to_native_string(json.dumps(definition, default=default_json_event_encoding))
                definition = json.loads(datadog_agent.obfuscate_sql_exec_plan(plan))
                if not isinstance(definition, dict):
                    raise ValueError('Agent returned an invalid Db2 plan')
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
                self._count_error('plan-too-large')
                return False
            self._check.database_monitoring_query_sample(payload)
        except Exception:
            self._count_error('load-plan-unknown')
            return False
        return True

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
) -> dict[str, Any]:
    """Load one explain request using the key returned by Db2, then roll back before building the plan."""
    connection = plan_connection.ensure_connected()
    try:
        schema, key = _explain_section(connection, executable_id, member, explain_schema)
        schema = '"' + schema.replace('"', '""') + '"'
        (instance,) = _read_explain_rows(
            connection, schema, 'EXPLAIN_INSTANCE', 'QUERYOPT, ISOLATION', EXPLAIN_KEY, key, query_timeout
        )
        (statement,) = _read_explain_rows(
            connection,
            schema,
            'EXPLAIN_STATEMENT',
            'EXPLAIN_LEVEL, STMTNO, SECTNO, TOTAL_COST',
            EXPLAIN_KEY + " AND EXPLAIN_LEVEL = 'S'",
            key,
            query_timeout,
        )
        section = (*key, statement['stmtno'], statement['sectno'])
        plan_rows = {
            name: _read_explain_rows(
                connection,
                schema,
                table,
                columns,
                EXPLAIN_KEY + SECTION_KEY + suffix,
                section,
                query_timeout,
                order_by=order_by,
            )
            for name, (table, columns, suffix, order_by) in EXPLAIN_READS.items()
        }
    finally:
        try:
            if not ibm_db.rollback(connection):
                raise ValueError('Db2 rollback returned false')
        except Exception as error:
            plan_connection.close()
            raise PlanReadError('ROLLBACK', error) from None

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
    *,
    order_by: str = '',
) -> list[dict[str, Any]]:
    object_name = f'{schema}.{table}'
    sql = f'/* DDIGNORE */ SELECT {columns} FROM {object_name} WHERE {where}'
    if order_by:
        sql += f' ORDER BY {order_by}'
    try:
        cursor = ibm_db.prepare(connection, sql, {ibm_db.SQL_ATTR_QUERY_TIMEOUT: query_timeout})
        try:
            ibm_db.execute(cursor, params)
            rows = []
            while (row := ibm_db.fetch_assoc(cursor)) is not False:
                rows.append(row)
            return rows
        finally:
            ibm_db.free_stmt(cursor)
    except Exception as error:
        raise PlanReadError(object_name, error) from None


def agent_supports_db2_plans() -> bool:
    probe = """{"operator_type":"TBSCAN","predicate_text":"(Q1.C1 = 'dd-probe')"}"""
    try:
        result = json.loads(datadog_agent.obfuscate_sql_exec_plan(probe))
        predicate = result['predicate_text']
        return (
            result['operator_type'] == 'TBSCAN'
            and isinstance(predicate, str)
            and '?' in predicate
            and predicate.strip() != '?'
            and 'dd-probe' not in predicate
        )
    except Exception:
        return False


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
            **_fields(row, 'operator_id', 'operator_type', 'total_cost', 'first_row_cost'),
            'inputs': [],
            'arguments': [],
            'predicates': [],
        }
        for row in operators
    }
    output_counts = {}
    for stream in streams:
        count = stream['stream_count']
        source_type = stream['source_type'].strip()
        if source_type == 'O':
            output_counts[stream['source_id']] = count
        if stream['target_type'].strip() == 'O' and stream['target_id'] in operators_by_id:
            edge = {'source_type': source_type, 'stream_count': count}
            if source_type == 'O':
                edge.update(_fields(stream, 'source_id'))
            else:
                edge.update(_fields(stream, 'object_schema', 'object_name'))
            operators_by_id[stream['target_id']]['inputs'].append(edge)

    for operator_id, operator in operators_by_id.items():
        inputs = operator['inputs']
        operator['stream_count'] = output_counts.get(operator_id, inputs[0]['stream_count'] if inputs else None)

    for row in arguments:
        argument_type = row['argument_type'].rstrip()
        if argument_type in PLAN_ARGUMENT_TYPES and row['operator_id'] in operators_by_id:
            operators_by_id[row['operator_id']]['arguments'].append(
                {'argument_type': argument_type, 'argument_value': row['argument_value']}
            )

    predicates_by_operator = defaultdict(list)
    for row in predicates:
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
        predicates_by_operator[row['operator_id']].append(predicate)
    for operator_id, operator in operators_by_id.items():
        operator['predicates'] = predicates_by_operator[operator_id]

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
