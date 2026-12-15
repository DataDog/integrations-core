# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, overload

DDIGNORE_COMMENT: str = '/* DDIGNORE */'


def _compile_sql_comment(attributes: Mapping[str, Any]) -> str:
    if not attributes:
        return ''

    comment = ','.join(f"{key}='{value}'" for key, value in attributes.items() if value is not None and value != '')
    return f'/* {comment} */' if comment else ''


DD_QUERY_ATTRIBUTES: Mapping[str, str] = MappingProxyType({'service': 'datadog-agent'})
AGENT_SERVICE_COMMENT: str = _compile_sql_comment(DD_QUERY_ATTRIBUTES)


def _match_dollar_quote_tag(sql: str, pos: int) -> str | None:
    length = len(sql)
    i = pos + 1
    if i < length and sql[i] == '$':
        return '$$'
    if i < length and (sql[i].isalpha() or sql[i] == '_'):
        i += 1
        while i < length and (sql[i].isalnum() or sql[i] == '_'):
            i += 1
        if i < length and sql[i] == '$':
            return sql[pos : i + 1]
    return None


def _find_trailing_line_comment(sql: str) -> int:
    """Return the index of a `--` line comment on the last line of `sql`, or `-1` if none."""
    last_nl = sql.rfind('\n')
    if '--' not in sql[last_nl + 1 :]:
        return -1

    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < length:
                if sql[i] == quote:
                    if i + 1 < length and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
        elif ch == '$':
            tag = _match_dollar_quote_tag(sql, i)
            if tag is not None:
                end = sql.find(tag, i + len(tag))
                if end == -1:
                    return -1
                i = end + len(tag)
            else:
                i += 1
        elif ch == '-' and i + 1 < length and sql[i + 1] == '-':
            if i > last_nl:
                return i
            nl = sql.find('\n', i + 2)
            if nl == -1:
                return i
            i = nl + 1
        elif ch == '/' and i + 1 < length and sql[i + 1] == '*':
            end = sql.find('*/', i + 2)
            if end == -1:
                return -1
            i = end + 2
        else:
            i += 1
    return -1


def _append_sql_comment(body: str, comment: str) -> str:
    line_comment_idx = _find_trailing_line_comment(body)
    if line_comment_idx != -1:
        before = body[:line_comment_idx].rstrip()
        if before.endswith(';'):
            stmt = before[:-1].rstrip()
            if not stmt:
                return f'{comment}; {body[line_comment_idx:]}'
            sep = '\n' if _find_trailing_line_comment(stmt) != -1 else ' '
            return f'{stmt}{sep}{comment}; {body[line_comment_idx:]}'
        return f'{body}\n{comment}'

    if body.endswith(';'):
        stmt = body[:-1].rstrip()
        if not stmt:
            return f'{comment};'
        sep = '\n' if _find_trailing_line_comment(stmt) != -1 else ' '
        return f'{stmt}{sep}{comment};'

    return f'{body} {comment}'


@overload
def apply_sql_comment(
    sql: str,
    comment: str = ...,
    *,
    prepend: bool = ...,
    ignore_query_metric: bool = ...,
) -> str: ...


@overload
def apply_sql_comment[T](
    sql: T,
    comment: str = ...,
    *,
    prepend: bool = ...,
    ignore_query_metric: bool = ...,
) -> T: ...


def apply_sql_comment(
    sql: Any,
    comment: str = AGENT_SERVICE_COMMENT,
    *,
    prepend: bool = True,
    ignore_query_metric: bool = False,
) -> Any:
    """
    Apply a pre-formatted SQL comment (and optionally `DDIGNORE_COMMENT`) to `sql`.

    Non-string queries (such as `psycopg.sql.Composable`) are returned unchanged.
    When `prepend=False`, comments are placed before any terminating semicolon and
    outside trailing `--` line comments. Leading `/* DDIGNORE */` markers already
    present on `sql` are preserved without duplication (kept leading when `prepend=True`
    and moved trailing alongside `comment` when `prepend=False`).
    """
    if not isinstance(sql, str):
        return sql
    if not comment and not ignore_query_metric:
        return sql

    stripped = sql.strip()
    if not stripped:
        return ''

    has_ddignore = stripped.startswith(DDIGNORE_COMMENT)
    body = stripped[len(DDIGNORE_COMMENT) :].lstrip() if has_ddignore else stripped
    ddignore = ignore_query_metric or has_ddignore

    if ddignore and comment:
        full_comment = f'{DDIGNORE_COMMENT} {comment}' if prepend else f'{comment} {DDIGNORE_COMMENT}'
    elif ddignore:
        full_comment = DDIGNORE_COMMENT
    else:
        full_comment = comment

    if not body:
        return full_comment
    if prepend:
        return f'{full_comment} {body}'
    return _append_sql_comment(body, full_comment)


def generate_sql_comment(**kwargs: Any) -> str:
    """
    Generate a SQL comment from key-value pairs.
    Returns an empty string if no arguments are provided or if all values are `None` or empty.

    Example:
    >>> generate_sql_comment(foo='bar', baz='qux')
    "/* foo='bar',baz='qux' */"
    """
    return _compile_sql_comment(kwargs)


def add_sql_comment(sql: str, prepand: bool = True, **kwargs: Any) -> str:
    """
    Prepend or append a SQL comment to a SQL statement from key-value pairs.
    Returns the original SQL statement if no arguments are provided or if all values are `None` or empty.

    Example:
    >>> add_sql_comment('SELECT * FROM table', foo='bar', baz='qux')
    "/* foo='bar',baz='qux' */ SELECT * FROM table"
    >>> add_sql_comment('SELECT * FROM table', False, foo='bar', baz='qux')
    "SELECT * FROM table /* foo='bar',baz='qux' */"
    """
    comment = _compile_sql_comment(kwargs)
    return apply_sql_comment(sql, comment, prepend=prepand)
