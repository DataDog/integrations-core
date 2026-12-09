# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from re import compile
from typing import TYPE_CHECKING, Any

import ibm_db

from datadog_checks.base.agent import datadog_agent
from datadog_checks.base.utils.db.query_metrics import obfuscate_statement
from datadog_checks.base.utils.serialization import json

from .utils import OBFUSCATION_OPTIONS

if TYPE_CHECKING:
    from .connection import Db2Connection

MAX_PREDICATE_BYTES = 16 * 1024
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
