# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import pytest

from datadog_checks.base.utils.db.sql_commenter import (
    AGENT_SERVICE_COMMENT,
    CommenterCursorMixin,
    CommenterCursorWrapper,
    add_sql_comment,
    generate_sql_comment,
)


class FakeCursor:
    def __init__(self, return_self=False):
        self.executed = []
        self.return_self = return_self
        self.description = None
        self._rows = []
        self._row_index = 0
        self.closed = False
        self.entered = False
        self.exited = False
        self._next_result_sets = []

    def set_results(self, columns, rows):
        self.description = [(col,) for col in columns]
        self._rows = list(rows)
        self._row_index = 0

    def queue_next_result_set(self, columns, rows):
        self._next_result_sets.append((columns, rows))

    def execute(self, query, *args, **kwargs):
        self.executed.append((query, args, kwargs))
        return self if self.return_self else len(self._rows)

    def nextset(self):
        if not self._next_result_sets:
            return None
        columns, rows = self._next_result_sets.pop(0)
        self.set_results(columns, rows)
        return True

    def fetchall(self):
        rows = self._rows[self._row_index :]
        self._row_index = len(self._rows)
        return rows

    def fetchone(self):
        if self._row_index >= len(self._rows):
            return None
        row = self._rows[self._row_index]
        self._row_index += 1
        return row

    def close(self):
        self.closed = True

    def __iter__(self):
        return iter(self._rows)


class FakeContextManagerCursor(FakeCursor):
    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.exited = True
        self.closed = True
        return False


class TestSQLCommenter:
    def test_generate_sql_comment(self):
        assert generate_sql_comment(foo='bar', baz='qux') == "/* foo='bar',baz='qux' */"

    def test_generate_sql_comment_empty(self):
        assert generate_sql_comment() == ""

    def test_generate_sql_comment_none(self):
        assert generate_sql_comment(foo=None, baz='qux') == "/* baz='qux' */"

    @pytest.mark.parametrize(
        'kwargs',
        [
            pytest.param({'foo': None}, id='single-none'),
            pytest.param({'foo': ''}, id='single-empty'),
            pytest.param({'foo': None, 'bar': ''}, id='all-empty-or-none'),
        ],
    )
    def test_generate_sql_comment_all_empty_values(self, kwargs):
        assert generate_sql_comment(**kwargs) == ''
        assert add_sql_comment('SELECT 1', **kwargs) == 'SELECT 1'

    @pytest.mark.parametrize(
        'sql,prepand,expected',
        [
            pytest.param('SELECT * FROM table', True, "/* foo='bar',baz='qux' */ SELECT * FROM table", id='prepand'),
            pytest.param('SELECT * FROM table', False, "SELECT * FROM table /* foo='bar',baz='qux' */", id='append'),
            pytest.param(
                'SELECT * FROM table;', False, "SELECT * FROM table /* foo='bar',baz='qux' */;", id='append_semicolon'
            ),
            pytest.param('', True, '', id='empty_sql'),
        ],
    )
    def test_add_sql_comment(self, sql, prepand, expected):
        assert add_sql_comment(sql, prepand, foo='bar', baz='qux') == expected

    def test_add_sql_comment_empty(self):
        assert add_sql_comment('SELECT * FROM table') == 'SELECT * FROM table'


class TestCommenterCursorMixin:
    def test_prepends_agent_comment_and_forwards_args(self):
        class TestCursor(CommenterCursorMixin, FakeCursor):
            pass

        cursor = TestCursor()
        cursor.execute('SELECT %s', (1,), binary=True)

        assert cursor.executed == [
            ("/* service='datadog-agent' */ SELECT %s", ((1,),), {'binary': True}),
        ]

    def test_non_string_query_passes_through_unchanged(self):
        class TestCursor(CommenterCursorMixin, FakeCursor):
            pass

        composable = object()
        cursor = TestCursor()
        cursor.execute(composable, (1,))

        assert cursor.executed == [(composable, ((1,),), {})]

    def test_subclass_can_customize_attributes_and_position(self):
        class AppendingCursor(CommenterCursorMixin, FakeCursor):
            comment_attributes = {'service': 'custom-svc', 'env': 'prod'}
            prepend_comment = False

        cursor = AppendingCursor()
        cursor.execute('SELECT 1;')

        assert cursor.executed == [("SELECT 1 /* service='custom-svc',env='prod' */;", (), {})]


class TestCommenterCursorWrapper:
    def test_execute_comments_query_and_preserves_chaining(self):
        raw_self = FakeCursor(return_self=True)
        raw_self.set_results(['n'], [(1,), (2,)])
        wrapper = CommenterCursorWrapper(raw_self)

        returned = wrapper.execute('SELECT 1', ('p',), flag=True)
        assert returned is wrapper
        assert raw_self.executed == [(f"{AGENT_SERVICE_COMMENT} SELECT 1", (('p',),), {'flag': True})]
        assert wrapper.description == [('n',)]
        assert list(wrapper) == [(1,), (2,)]

        # Non-string queries pass through untouched
        composable = object()
        wrapper.execute(composable)
        assert raw_self.executed[-1] == (composable, (), {})

        # Non-self return values (such as row counts) are returned unchanged
        raw_count = FakeCursor(return_self=False)
        raw_count.set_results(['n'], [(1,), (2,)])
        count_wrapper = CommenterCursorWrapper(raw_count, attributes={'service': 'custom'}, prepend=False)
        assert count_wrapper.execute('SELECT 1') == 2
        assert raw_count.executed == [("SELECT 1 /* service='custom' */", (), {})]

    @pytest.mark.parametrize(
        'cursor_cls,expect_cm_hooks',
        [
            pytest.param(FakeContextManagerCursor, True, id='with-context-manager'),
            pytest.param(FakeCursor, False, id='close-fallback'),
        ],
    )
    def test_context_manager_yields_wrapper_and_closes(self, cursor_cls, expect_cm_hooks):
        raw = cursor_cls()
        wrapper = CommenterCursorWrapper(raw)

        with wrapper as entered:
            assert entered is wrapper
            entered.execute('SELECT 1')

        assert raw.executed == [("/* service='datadog-agent' */ SELECT 1", (), {})]
        assert raw.closed is True
        assert raw.entered is expect_cm_hooks
        assert raw.exited is expect_cm_hooks

    def test_dict_fetching_and_column_cache_reset(self):
        raw = FakeCursor()
        raw.set_results(['id', 'name'], [(1, 'a'), (2, 'b')])
        raw.queue_next_result_set(['total'], [(42,)])
        wrapper = CommenterCursorWrapper(raw)

        assert wrapper.fetchone_dict() == {'id': 1, 'name': 'a'}
        assert wrapper.fetchone_dict() == {'id': 2, 'name': 'b'}
        assert wrapper.fetchone_dict() is None

        # Advancing to a new result set must invalidate cached column names
        assert wrapper.nextset() is True
        assert wrapper.fetchall_dict() == [{'total': 42}]

        # Executing a new query must also invalidate cached column names
        wrapper.execute('SELECT x')
        raw.set_results(['x'], [(99,)])
        assert wrapper.fetchall_dict() == [{'x': 99}]
