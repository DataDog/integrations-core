# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from collections import defaultdict
from typing import Any

from datadog_checks.base.agent import datadog_agent
from datadog_checks.base.utils.db.query_metrics import obfuscate_statement
from datadog_checks.base.utils.serialization import json

from .utils import OBFUSCATION_OPTIONS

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
