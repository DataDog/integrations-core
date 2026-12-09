# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Iterator, Mapping
from types import MappingProxyType
from typing import Any

DDIGNORE_COMMENT: str = '/* DDIGNORE */'


def _compile_sql_comment(attributes: Mapping[str, Any]) -> str:
    if not attributes:
        return ''

    comment = ','.join(f"{key}='{value}'" for key, value in attributes.items() if value is not None and value != '')
    return f'/* {comment} */' if comment else ''


def _has_line_comment(line: str) -> bool:
    in_single_quote = False
    i = 0
    length = len(line)
    while i < length:
        ch = line[i]
        if ch == "'":
            if in_single_quote and i + 1 < length and line[i + 1] == "'":
                i += 2
                continue
            in_single_quote = not in_single_quote
        elif not in_single_quote and ch == '-' and i + 1 < length and line[i + 1] == '-':
            return True
        i += 1
    return False


def _apply_sql_comment(
    sql: str,
    comment: str,
    *,
    prepend: bool = True,
    ignore_query_metric: bool = False,
) -> str:
    if not comment and not ignore_query_metric:
        return sql

    stripped = sql.strip()
    if not stripped:
        return ''

    has_ddignore = stripped.startswith(DDIGNORE_COMMENT)
    body = stripped[len(DDIGNORE_COMMENT) :].lstrip() if has_ddignore else stripped

    if comment:
        if prepend:
            body = f'{comment} {body}' if body else comment
        else:
            last_line = body.rsplit('\n', 1)[-1]
            if '--' in last_line and _has_line_comment(last_line):
                body = f'{body}\n{comment}'
            elif body.endswith(';'):
                body = f'{body[:-1]} {comment};'
            else:
                body = f'{body} {comment}'

    if ignore_query_metric or has_ddignore:
        return f'{DDIGNORE_COMMENT} {body}' if body else DDIGNORE_COMMENT
    return body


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
    return _apply_sql_comment(sql, comment, prepend=prepand)


DD_QUERY_ATTRIBUTES: Mapping[str, str] = MappingProxyType({'service': 'datadog-agent'})
AGENT_SERVICE_COMMENT: str = _compile_sql_comment(DD_QUERY_ATTRIBUTES)


class CommenterCursorMixin:
    """
    Mixin for DB-API cursor classes that adds a SQL comment to queries executed via
    `execute()` and `executemany()`.

    Place before the driver's cursor base class in the inheritance list, for example:
    `class CommenterCursor(CommenterCursorMixin, pymysql.cursors.Cursor): pass`.

    Override `comment_attributes` or `prepend_comment` on a subclass to customize the emitted
    comment, or pass `prepend_comment` / `ignore_query_metric` per call.
    """

    comment_attributes: Mapping[str, Any] = DD_QUERY_ATTRIBUTES
    prepend_comment: bool = True
    _compiled_comment: str = AGENT_SERVICE_COMMENT

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if 'comment_attributes' in cls.__dict__:
            attrs = cls.comment_attributes
            cls._compiled_comment = (
                AGENT_SERVICE_COMMENT if attrs is DD_QUERY_ATTRIBUTES else _compile_sql_comment(attrs)
            )

    def comment_query(
        self,
        query: Any,
        *,
        prepend_comment: bool | None = None,
        ignore_query_metric: bool = False,
    ) -> Any:
        if not isinstance(query, str):
            return query
        comment = (
            self._compiled_comment
            if self.comment_attributes is type(self).comment_attributes
            else _compile_sql_comment(self.comment_attributes)
        )
        prepend = self.prepend_comment if prepend_comment is None else prepend_comment
        return _apply_sql_comment(query, comment, prepend=prepend, ignore_query_metric=ignore_query_metric)

    def execute(
        self,
        query: Any,
        *args: Any,
        prepend_comment: bool | None = None,
        ignore_query_metric: bool = False,
        **kwargs: Any,
    ) -> Any:
        query = self.comment_query(query, prepend_comment=prepend_comment, ignore_query_metric=ignore_query_metric)
        return super().execute(query, *args, **kwargs)

    def executemany(
        self,
        query: Any,
        *args: Any,
        prepend_comment: bool | None = None,
        ignore_query_metric: bool = False,
        **kwargs: Any,
    ) -> Any:
        query = self.comment_query(query, prepend_comment=prepend_comment, ignore_query_metric=ignore_query_metric)
        return super().executemany(query, *args, **kwargs)


class CommenterCursorWrapper:
    """
    Wrapper around a DB-API cursor that adds a SQL comment before executing each query.

    Use this instead of `CommenterCursorMixin` when the underlying cursor class cannot be
    subclassed (for example, C-extension cursors such as `pyodbc.Cursor`).
    """

    __slots__ = ('_cursor', '_compiled_comment', '_prepend_comment')

    def __init__(
        self,
        cursor: Any,
        attributes: Mapping[str, Any] = DD_QUERY_ATTRIBUTES,
        prepend_comment: bool = True,
    ) -> None:
        self._cursor = cursor
        self._compiled_comment = (
            AGENT_SERVICE_COMMENT if attributes is DD_QUERY_ATTRIBUTES else _compile_sql_comment(attributes)
        )
        self._prepend_comment = prepend_comment

    def comment_query(
        self,
        query: Any,
        *,
        prepend_comment: bool | None = None,
        ignore_query_metric: bool = False,
    ) -> Any:
        if not isinstance(query, str):
            return query
        prepend = self._prepend_comment if prepend_comment is None else prepend_comment
        return _apply_sql_comment(
            query, self._compiled_comment, prepend=prepend, ignore_query_metric=ignore_query_metric
        )

    def execute(
        self,
        query: Any,
        *args: Any,
        prepend_comment: bool | None = None,
        ignore_query_metric: bool = False,
        **kwargs: Any,
    ) -> Any:
        query = self.comment_query(query, prepend_comment=prepend_comment, ignore_query_metric=ignore_query_metric)
        result = self._cursor.execute(query, *args, **kwargs)
        return self if result is self._cursor else result

    def executemany(
        self,
        query: Any,
        *args: Any,
        prepend_comment: bool | None = None,
        ignore_query_metric: bool = False,
        **kwargs: Any,
    ) -> Any:
        query = self.comment_query(query, prepend_comment=prepend_comment, ignore_query_metric=ignore_query_metric)
        result = self._cursor.executemany(query, *args, **kwargs)
        return self if result is self._cursor else result

    def __getattr__(self, item: str) -> Any:
        return getattr(self._cursor, item)

    def __enter__(self) -> "CommenterCursorWrapper":
        if hasattr(self._cursor, '__enter__'):
            self._cursor.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        if hasattr(self._cursor, '__exit__'):
            return self._cursor.__exit__(exc_type, exc_val, exc_tb)
        self._cursor.close()
        return False

    def __iter__(self) -> Iterator[Any]:
        return iter(self._cursor)
