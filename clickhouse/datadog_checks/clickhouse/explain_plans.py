# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import re
from enum import Enum
from typing import TYPE_CHECKING, Callable, Iterator

if TYPE_CHECKING:
    from datadog_checks.clickhouse import ClickhouseCheck

from datadog_checks.base.utils.db.sql import compute_exec_plan_signature
from datadog_checks.base.utils.db.utils import RateLimitingTTLCache
from datadog_checks.base.utils.serialization import json

SUPPORTED_EXPLAIN_STATEMENTS = frozenset({'select', 'with'})

_CLICKHOUSE_PLAN_STATS_KEYS = frozenset(
    {
        'Estimated Rows',
        'Estimated Cost',
        'Estimated Total Rows',
    }
)

# Keys whose string values always contain SQL expressions and may embed literal values.
_CLICKHOUSE_PLAN_EXPRESSION_KEYS = frozenset(
    {
        'Filter Column',  # e.g. "notLike(query, '%secret%'_String)"
        'Condition',  # e.g. "equals(user_id, 12345)" in Index nodes
        'Clauses',  # e.g. "[(__table1.sku) = (__table2.sku)]" in Join nodes
    }
)

# Action node types whose Result Name embeds the full expression with literals.
_CLICKHOUSE_EXPRESSION_ACTION_TYPES = frozenset({'COLUMN', 'FUNCTION'})


def _obfuscate_clickhouse_plan(node: object) -> object:
    """Recursively redact expression fields that may contain literal values."""
    if isinstance(node, list):
        return [_obfuscate_clickhouse_plan(item) for item in node]
    if isinstance(node, dict):
        node_type = node.get('Node Type', '')
        result = {}
        for k, v in node.items():
            if k in _CLICKHOUSE_PLAN_EXPRESSION_KEYS:
                result[k] = '?'
            elif k == 'Result Name' and node_type in _CLICKHOUSE_EXPRESSION_ACTION_TYPES:
                result[k] = '?'
            elif k == 'Name' and isinstance(v, str) and ("'" in v or '(' in v):
                # Input/Output Name derived from an expression, e.g.
                # "notLike(query, '%secret%'_String)" or "equals(user_id, 12345)".
                # ClickHouse uses the expression itself as the column name when
                # no alias is given, embedding both string and numeric literals.
                result[k] = '?'
            else:
                result[k] = _obfuscate_clickhouse_plan(v)
        return result
    return node


def _normalize_clickhouse_plan(node: object) -> object:
    """Recursively strip cost/stats fields from a ClickHouse plan node."""
    if isinstance(node, dict):
        return {k: _normalize_clickhouse_plan(v) for k, v in node.items() if k not in _CLICKHOUSE_PLAN_STATS_KEYS}
    if isinstance(node, list):
        return [_normalize_clickhouse_plan(item) for item in node]
    return node


# Tokens of a ClickHouse statement. String literals, quoted identifiers, heredocs and
# comments are single tokens, so text inside them is never read as SQL. Each
# alternative is linear: the repeated groups have disjoint first characters. Block
# comments nest, so `block` only marks where one starts.
_SQL_TOKEN_RE = re.compile(
    r"""
      (?P<space>\s+)
    | (?P<comment>--[^\n]*|//[^\n]*|\#[^\n]*)
    | (?P<block>/\*)
    | (?P<quoted>
          '(?:[^'\\]|\\.|'')*'
        | "(?:[^"\\]|\\.|"")*"
        | `(?:[^`\\]|\\.|``)*`
        | \$(?P<tag>\w*)\$.*?\$(?P=tag)\$
      )
    | (?P<unterminated>['"`]|\$\w*\$)
    | (?P<number>0[xX][0-9A-Fa-f](?:_?[0-9A-Fa-f])*\.[0-9A-Fa-f_]*|\d[\d_]*\.(?:\d\w*)?|\d\w*)
    | (?P<word>[^\W\d][\w$]*|\w+)
    | (?P<other>.)
    """,
    re.VERBOSE | re.DOTALL,
)

_BLOCK_COMMENT_DELIMITER_RE = re.compile(r'/\*|\*/')
_HAS_FORMAT_RE = re.compile(r'\bFORMAT\b', re.IGNORECASE)
_NOT_FORMAT_NAMES = frozenset(('SETTINGS', 'ASC', 'ASCENDING', 'DESC', 'DESCENDING'))

# Keywords after which FORMAT is an operand (a table, column or alias named `format`),
# not the start of the output clause.
_OPERAND_KEYWORDS = frozenset(
    (
        'AND AS BETWEEN BY CASE DISTINCT ELSE FROM HAVING ILIKE IN INTERVAL IS JOIN LIKE LIMIT NOT OFFSET ON OR'
        ' PREWHERE SELECT THEN USING WHEN WHERE WITH'
    ).split()
)

_SECONDS_PER_HOUR = 60 * 60


class DBExplainError(Enum):
    connection_error = 'connection_error'
    no_plans_possible = 'no_plans_possible'
    query_truncated = 'query_truncated'
    unknown_error = 'unknown_error'
    invalid_result = 'invalid_result'
    database_error = 'database_error'


class ClickhouseExplainPlans:
    """Collects execution plans for completed ClickHouse queries."""

    def __init__(self, check: ClickhouseCheck, config, execute_query_fn: Callable) -> None:
        self._check = check
        self._config = config
        self._log = check.log
        self._execute_query_fn = execute_query_fn

        plan_ttl = _SECONDS_PER_HOUR / max(1.0, float(config.explained_queries_per_hour_per_query))

        self._explained_statements_ratelimiter = RateLimitingTTLCache(
            maxsize=int(config.explained_queries_cache_maxsize),
            ttl=plan_ttl,
        )
        self._seen_samples_ratelimiter = RateLimitingTTLCache(
            maxsize=int(config.seen_samples_cache_maxsize),
            ttl=plan_ttl,
        )

    def _can_explain_statement(self, statement: str) -> bool:
        """Return True if this statement type supports EXPLAIN PLAN."""
        if not statement:
            return False
        first_token = statement.strip().split()[0].lower()
        return first_token in SUPPORTED_EXPLAIN_STATEMENTS

    @staticmethod
    def _strip_format_clause(query: str) -> str:
        """Strip the query's FORMAT clause, keeping any SETTINGS clause after it.

        clickhouse_connect appends its own FORMAT to the EXPLAIN, and a statement
        that keeps its original FORMAT fails with SYNTAX_ERROR. The clause is a
        top-level `FORMAT <name>` at the end of the query or followed only by
        `SETTINGS ...`, with an optional trailing `;`. The query is returned unchanged
        when it has no such clause or does not tokenize.
        """
        if not _HAS_FORMAT_RE.search(query):
            return query
        # (kind, text, parenthesis depth, end) of each token that is not whitespace or a comment.
        # Text is kept only for words (upper-cased) and punctuation.
        tokens: list[tuple[str | None, str, int, int]] = []
        depth = 0
        pos = 0
        while pos < len(query):
            match = _SQL_TOKEN_RE.match(query, pos)
            pos = match.end()
            kind = match.lastgroup
            if kind == 'block':
                pos = ClickhouseExplainPlans._block_comment_end(query, pos)
                if pos < 0:
                    return query
                continue
            if kind in ('space', 'comment'):
                continue
            if kind == 'unterminated':
                return query
            if kind == 'word':
                text = match.group().upper()
            elif kind == 'other':
                text = match.group()
                if text in ('(', '['):
                    depth += 1
                elif text in (')', ']'):
                    depth -= 1
            else:
                text = ''
            tokens.append((kind, text, depth, pos))

        # clickhouse_connect strips a trailing `;` itself.
        while tokens and tokens[-1][1] == ';':
            tokens.pop()

        for i in range(len(tokens) - 2, 0, -1):
            kind, text, depth, _ = tokens[i]
            if kind != 'word' or text != 'FORMAT' or depth != 0:
                continue
            name_kind, name, _, name_end = tokens[i + 1]
            # A sort direction after `format` means `format` is a sort expression (`ORDER BY x REGEXP format DESC`).
            if name_kind != 'word' or name in _NOT_FORMAT_NAMES or name in _OPERAND_KEYWORDS:
                continue
            if i + 2 < len(tokens) and tokens[i + 2][1] != 'SETTINGS':
                continue
            prev_kind, prev, _, prev_end = tokens[i - 1]
            # A keyword after `.` is a column name (`t.from`). Elsewhere, a keyword-named alias
            # cannot be told from the keyword, so the query is left unchanged.
            prev_is_column = i >= 2 and tokens[i - 2][1] == '.'
            if prev_kind == 'word' and prev in _OPERAND_KEYWORDS and not prev_is_column:
                continue
            if prev_kind == 'other' and prev not in (')', ']'):
                continue
            # Cut from the end of the token before FORMAT, and drop trailing comments, so
            # no comment can swallow the FORMAT that clickhouse_connect appends.
            return query[:prev_end] + query[name_end : tokens[-1][3]]
        return query

    @staticmethod
    def _block_comment_end(query: str, pos: int) -> int:
        """Return the end of the nested block comment opened just before pos, or -1 if it is unterminated."""
        depth = 1
        for match in _BLOCK_COMMENT_DELIMITER_RE.finditer(query, pos):
            depth += 1 if match.group() == '/*' else -1
            if depth == 0:
                return match.end()
        return -1

    def _run_explain(self, statement: str) -> dict:
        """Execute EXPLAIN PLAN json = 1 and return the parsed plan as a dict."""
        statement = self._strip_format_clause(statement)
        explain_query = "EXPLAIN PLAN json = 1, indexes = 1, actions = 1 " + statement
        rows = self._execute_query_fn(explain_query)
        if not rows:
            raise ValueError("EXPLAIN PLAN returned no rows")
        plan_text = '\n'.join(str(row[0]) for row in rows if row)
        result = json.loads(plan_text)
        if isinstance(result, list):
            if not result:
                raise ValueError("EXPLAIN PLAN returned empty JSON array")
            return result[0]
        return result

    def _run_explain_safe(self, row: dict) -> tuple[dict | None, DBExplainError | None, str | None]:
        """
        Run EXPLAIN for a row, returning (plan_dict, error_code, error_msg).

        Uses the obfuscated statement to check supportability and the raw query for execution.
        """
        obfuscated_statement = row.get('statement', '')
        if not self._can_explain_statement(obfuscated_statement):
            return None, DBExplainError.no_plans_possible, None

        raw_query = row.get('query', '')
        try:
            plan_dict = self._run_explain(raw_query)
            return plan_dict, None, None
        except Exception as e:
            self._log.debug(
                "Failed to collect explain plan for query_signature=%s: %s",
                row.get('query_signature', ''),
                e,
            )
            return None, DBExplainError.database_error, str(type(e))

    def _collect_plan_for_statement(self, row: dict, tags_no_db: list[str]) -> dict | None:
        """
        Build a plan event dict for a row.

        Returns None if the plan should not be emitted (unsupported, rate limited, or obfuscation failed).
        """
        plan_dict, error_code, error_msg = self._run_explain_safe(row)

        if error_code == DBExplainError.no_plans_possible:
            return None

        collection_errors: list[dict] = []
        obfuscated_plan: str | None = None
        plan_signature: str | None = None

        if plan_dict is not None:
            try:
                obfuscated_plan = json.dumps(_obfuscate_clickhouse_plan(plan_dict))
                if isinstance(obfuscated_plan, bytes):
                    obfuscated_plan = obfuscated_plan.decode('utf-8')
                normalized_plan = json.dumps(_normalize_clickhouse_plan(plan_dict))
                if isinstance(normalized_plan, bytes):
                    normalized_plan = normalized_plan.decode('utf-8')
                plan_signature = compute_exec_plan_signature(normalized_plan)
            except Exception as e:
                self._log.debug("Failed to serialize explain plan: %s", e)
                collection_errors.append({'code': DBExplainError.invalid_result.value, 'message': str(e)})
        elif error_code is not None:
            collection_errors.append({'code': error_code.value, 'message': error_msg or ''})

        if plan_signature:
            statement_plan_sig = (row.get('databases', ''), row.get('query_signature', ''), plan_signature)
            if not self._seen_samples_ratelimiter.acquire(statement_plan_sig):
                return None

        return {
            'host': self._check.reported_hostname,
            'database_instance': self._check.database_identifier,
            'ddsource': 'clickhouse',
            'ddagentversion': self._check.agent_version,
            'dbm_type': 'plan',
            'timestamp': row.get('event_time_microseconds', 0) / 1000,
            'ddtags': ','.join(tags_no_db),
            'db': {
                'instance': row.get('databases', ''),
                'query_signature': row.get('query_signature', ''),
                'statement': row.get('statement', ''),
                'plan': {
                    'definition': obfuscated_plan,
                    'signature': plan_signature,
                    'collection_errors': collection_errors if collection_errors else None,
                },
                'metadata': {
                    'tables': row.get('dd_tables'),
                    'commands': row.get('dd_commands'),
                },
            },
            'clickhouse': {
                'user': row.get('user', ''),
                'query_kind': row.get('query_kind', ''),
                'query_duration_ms': row.get('query_duration_ms', 0),
            },
        }

    def _collect_plans(self, rows: list[dict], tags_no_db: list[str]) -> Iterator[dict]:
        """
        Yield plan events for rows that pass rate limiting.

        Uses two caches:
        - _explained_statements_ratelimiter: limits EXPLAIN execution per (databases, query_signature)
        - _seen_samples_ratelimiter: deduplicates per (databases, query_signature, plan_signature)
        """
        for row in rows:
            query_signature = row.get('query_signature', '')
            if not query_signature:
                continue
            if row.get('query_kind', '').lower() != 'select':
                continue
            if not self._can_explain_statement(row.get('statement', '')):
                continue
            rate_limit_key = (row.get('databases', ''), query_signature)
            if not self._explained_statements_ratelimiter.acquire(rate_limit_key):
                continue

            plan_event = self._collect_plan_for_statement(row, tags_no_db)
            if plan_event is not None:
                yield plan_event
