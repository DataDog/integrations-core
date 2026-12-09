# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Iterator, Mapping
from types import MappingProxyType
from typing import Any


def generate_sql_comment(**kwargs: Any) -> str:
    """
    Generate a SQL comment from key-value pairs.
    Returns an empty string if no arguments are provided or if all values are `None` or empty.

    Example:
    >>> generate_sql_comment(foo='bar', baz='qux')
    "/* foo='bar',baz='qux' */"
    """
    if not kwargs:
        return ''

    comment = ','.join(
        "{}='{}'".format(key, value) for key, value in kwargs.items() if value is not None and value != ''
    )
    if not comment:
        return ''

    return '/* {} */'.format(comment)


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
    comment = generate_sql_comment(**kwargs)
    if not comment:
        return sql

    sql = sql.strip()
    if not sql:
        return sql

    if prepand:
        sql = '{} {}'.format(comment, sql)
    else:
        if sql[-1] == ';':
            sql = '{} {};'.format(sql[:-1], comment)
        else:
            sql = '{} {}'.format(sql, comment)
    return sql


DD_QUERY_ATTRIBUTES: Mapping[str, str] = MappingProxyType({'service': 'datadog-agent'})
AGENT_SERVICE_COMMENT: str = generate_sql_comment(**DD_QUERY_ATTRIBUTES)


class CommenterCursorMixin:
    """
    Mixin for DB-API cursor classes that adds a SQL comment to queries executed via `execute()`.

    Place before the driver's cursor base class in the inheritance list, for example:
    `class CommenterCursor(CommenterCursorMixin, pymysql.cursors.Cursor): pass`.

    Override `comment_attributes` or `prepend_comment` on a subclass to customize the emitted comment.
    """

    comment_attributes: Mapping[str, Any] = DD_QUERY_ATTRIBUTES
    prepend_comment: bool = True

    def _comment_query(self, query: Any) -> Any:
        if isinstance(query, str):
            return add_sql_comment(query, prepand=self.prepend_comment, **self.comment_attributes)
        return query

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        query = self._comment_query(query)
        return super().execute(query, *args, **kwargs)


class CommenterCursorWrapper:
    """
    Wrapper around a DB-API cursor that adds a SQL comment before executing each query.

    Use this instead of `CommenterCursorMixin` when the underlying cursor class cannot be
    subclassed (for example, C-extension cursors such as `pyodbc.Cursor`).
    """

    def __init__(
        self,
        cursor: Any,
        attributes: Mapping[str, Any] = DD_QUERY_ATTRIBUTES,
        prepend: bool = True,
    ) -> None:
        self._cursor = cursor
        self._comment_attributes = attributes
        self._prepend = prepend
        self._columns: list[str] | None = None

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(query, str):
            query = add_sql_comment(query, prepand=self._prepend, **self._comment_attributes)
        self._columns = None
        result = self._cursor.execute(query, *args, **kwargs)
        return self if result is self._cursor else result

    def nextset(self) -> Any:
        self._columns = None
        return self._cursor.nextset()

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

    def _get_columns(self) -> list[str]:
        if self._columns is None:
            self._columns = [col[0] for col in (self._cursor.description or ())]
        return self._columns

    def fetchall_dict(self) -> list[dict[str, Any]]:
        columns = self._get_columns()
        return [dict(zip(columns, row)) for row in self._cursor.fetchall()]

    def fetchone_dict(self) -> dict[str, Any] | None:
        row = self._cursor.fetchone()
        if row is None:
            return None
        return dict(zip(self._get_columns(), row))
