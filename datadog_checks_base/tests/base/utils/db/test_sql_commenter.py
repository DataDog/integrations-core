# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import pytest

from datadog_checks.base.utils.db.sql_commenter import (
    AGENT_SERVICE_COMMENT,
    DDIGNORE_COMMENT,
    CommenterCursorMixin,
    CommenterCursorWrapper,
    add_sql_comment,
    generate_sql_comment,
)


class FakeCursor:
    def __init__(self, return_self=False):
        self.executed = []
        self.executed_many = []
        self.return_self = return_self
        self.description = None
        self._rows = []
        self.closed = False
        self.entered = False
        self.exited = False

    def execute(self, query, *args, **kwargs):
        self.executed.append((query, args, kwargs))
        return self if self.return_self else len(self._rows)

    def executemany(self, query, *args, **kwargs):
        self.executed_many.append((query, args, kwargs))
        return self if self.return_self else len(self._rows)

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

    @pytest.mark.parametrize(
        'sql,expected',
        [
            pytest.param('SELECT 1 -- trailing note', "SELECT 1 -- trailing note\n/* foo='bar' */", id='line-comment'),
            pytest.param(
                'SELECT 1 -- trailing note\n',
                "SELECT 1 -- trailing note\n/* foo='bar' */",
                id='line-comment-with-newline',
            ),
            pytest.param(
                'SELECT 1 -- trailing note;\n',
                "SELECT 1 -- trailing note;\n/* foo='bar' */",
                id='line-comment-with-semicolon',
            ),
            pytest.param(
                "SELECT '--' FROM t;",
                "SELECT '--' FROM t /* foo='bar' */;",
                id='dashes-inside-string-literal',
            ),
            pytest.param(
                "SELECT 'it''s -- fine' -- real comment",
                "SELECT 'it''s -- fine' -- real comment\n/* foo='bar' */",
                id='escaped-quote-before-line-comment',
            ),
            pytest.param(
                '-- header comment\nSELECT 1;',
                "-- header comment\nSELECT 1 /* foo='bar' */;",
                id='earlier-line-comment-only',
            ),
            pytest.param(
                "SELECT 'a\nb -- c';",
                "SELECT 'a\nb -- c' /* foo='bar' */;",
                id='dashes-inside-multiline-string-literal',
            ),
            pytest.param(
                "-- don't modify this query\nSELECT 1 -- trailing note",
                "-- don't modify this query\nSELECT 1 -- trailing note\n/* foo='bar' */",
                id='apostrophe-in-earlier-line-comment',
            ),
            pytest.param(
                "/* agent's query */\nSELECT 1 -- trailing note",
                "/* agent's query */\nSELECT 1 -- trailing note\n/* foo='bar' */",
                id='apostrophe-in-earlier-block-comment',
            ),
            pytest.param(
                'SELECT 1 /* -- not a line comment */;',
                "SELECT 1 /* -- not a line comment */ /* foo='bar' */;",
                id='dashes-inside-block-comment',
            ),
        ],
    )
    def test_add_sql_comment_append_handles_line_comments(self, sql, expected):
        assert add_sql_comment(sql, False, foo='bar') == expected

    @pytest.mark.parametrize(
        'sql,prepand,expected',
        [
            pytest.param(
                '\n/* DDIGNORE */\nSELECT 1',
                True,
                f"{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT} SELECT 1",
                id='prepend-keeps-ddignore-first',
            ),
            pytest.param(
                '\n/* DDIGNORE */\nSELECT 1',
                False,
                f"{DDIGNORE_COMMENT} SELECT 1 {AGENT_SERVICE_COMMENT}",
                id='append-keeps-ddignore-first',
            ),
            pytest.param(
                '/* DDIGNORE */',
                False,
                f"{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT}",
                id='append-ddignore-only',
            ),
        ],
    )
    def test_add_sql_comment_preserves_leading_ddignore(self, sql, prepand, expected):
        assert add_sql_comment(sql, prepand, service='datadog-agent') == expected


class TestCommenterCursorMixin:
    def test_execute_and_executemany_comment_and_forward_args(self):
        class TestCursor(CommenterCursorMixin, FakeCursor):
            pass

        cursor = TestCursor()
        cursor.execute('SELECT %s', (1,), binary=True)
        cursor.executemany('INSERT INTO t VALUES (%s)', [(1,), (2,)])

        composable = object()
        cursor.execute(composable, (1,))

        assert cursor.executed == [
            ("/* service='datadog-agent' */ SELECT %s", ((1,),), {'binary': True}),
            (composable, ((1,),), {}),
        ]
        assert cursor.executed_many == [
            ("/* service='datadog-agent' */ INSERT INTO t VALUES (%s)", ([(1,), (2,)],), {}),
        ]

    def test_per_call_placement_and_ddignore(self):
        class TestCursor(CommenterCursorMixin, FakeCursor):
            pass

        cursor = TestCursor()
        cursor.execute('SELECT 1', ignore_query_metric=True)
        cursor.execute('/* DDIGNORE */ SELECT 2', ignore_query_metric=True)
        cursor.execute('{CALL sp_test}', prepend_comment=False)

        assert cursor.executed == [
            (f"{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT} SELECT 1", (), {}),
            (f"{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT} SELECT 2", (), {}),
            (f"{{CALL sp_test}} {AGENT_SERVICE_COMMENT}", (), {}),
        ]

    def test_subclass_and_instance_customization(self):
        class CustomCursor(CommenterCursorMixin, FakeCursor):
            # Keys named 'sql' / 'prepand' must not collide with add_sql_comment's signature
            comment_attributes = {'sql': 'custom', 'prepand': 'ok'}
            prepend_comment = False

        cursor = CustomCursor()
        cursor.execute('SELECT 1;')

        cursor.comment_attributes = {'service': 'override'}
        cursor.execute('SELECT 2;', prepend_comment=True)

        assert cursor.executed == [
            ("SELECT 1 /* sql='custom',prepand='ok' */;", (), {}),
            ("/* service='override' */ SELECT 2;", (), {}),
        ]


class TestCommenterCursorWrapper:
    def test_execute_and_executemany_comment_and_preserve_chaining(self):
        raw_self = FakeCursor(return_self=True)
        raw_self.description = [('n',)]
        raw_self._rows = [(1,), (2,)]
        wrapper = CommenterCursorWrapper(raw_self)

        returned = wrapper.execute('SELECT 1', ('p',), flag=True)
        assert returned is wrapper
        assert wrapper.description == [('n',)]
        assert list(wrapper) == [(1,), (2,)]

        # Per-call placement and DDIGNORE override
        wrapper.execute('{CALL sp_test}', prepend_comment=False)
        wrapper.execute('SELECT 2', ignore_query_metric=True)

        # executemany comments string queries and preserves self chaining
        assert wrapper.executemany('INSERT INTO t VALUES (?)', [(1,), (2,)]) is wrapper

        # Non-string queries pass through untouched
        composable = object()
        wrapper.execute(composable)

        assert raw_self.executed == [
            (f"{AGENT_SERVICE_COMMENT} SELECT 1", (('p',),), {'flag': True}),
            (f"{{CALL sp_test}} {AGENT_SERVICE_COMMENT}", (), {}),
            (f"{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT} SELECT 2", (), {}),
            (composable, (), {}),
        ]
        assert raw_self.executed_many == [
            (f"{AGENT_SERVICE_COMMENT} INSERT INTO t VALUES (?)", ([(1,), (2,)],), {}),
        ]

        # Non-self return values (such as row counts) are returned unchanged
        raw_count = FakeCursor(return_self=False)
        raw_count._rows = [(1,), (2,)]
        count_wrapper = CommenterCursorWrapper(raw_count, attributes={'sql': 'custom'}, prepend_comment=False)
        assert count_wrapper.execute('SELECT 1') == 2
        assert raw_count.executed == [("SELECT 1 /* sql='custom' */", (), {})]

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

        assert raw.executed == [(f"{AGENT_SERVICE_COMMENT} SELECT 1", (), {})]
        assert raw.closed is True
        assert raw.entered is expect_cm_hooks
        assert raw.exited is expect_cm_hooks
