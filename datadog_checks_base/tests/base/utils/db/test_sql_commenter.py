# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from typing import Any

import pytest

from datadog_checks.base.utils.db.sql_commenter import (
    AGENT_SERVICE_COMMENT,
    DD_QUERY_ATTRIBUTES,
    DDIGNORE_COMMENT,
    add_sql_comment,
    apply_sql_comment,
    generate_sql_comment,
)


class TestSQLCommenter:
    def test_generate_sql_comment(self):
        assert generate_sql_comment(foo='bar', baz='qux') == "/* foo='bar',baz='qux' */"

    def test_generate_sql_comment_empty(self):
        assert generate_sql_comment() == ''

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
    def test_generate_sql_comment_all_empty_values(self, kwargs: dict[str, Any]):
        assert generate_sql_comment(**kwargs) == ''
        assert add_sql_comment('SELECT 1', **kwargs) == 'SELECT 1'

    def test_shared_agent_constants(self):
        assert AGENT_SERVICE_COMMENT == generate_sql_comment(**DD_QUERY_ATTRIBUTES)
        assert AGENT_SERVICE_COMMENT == "/* service='datadog-agent' */"

    @pytest.mark.parametrize(
        'sql,prepand,expected',
        [
            pytest.param('SELECT * FROM table', True, "/* foo='bar',baz='qux' */ SELECT * FROM table", id='prepand'),
            pytest.param('SELECT * FROM table', False, "SELECT * FROM table /* foo='bar',baz='qux' */", id='append'),
            pytest.param(
                'SELECT * FROM table;',
                False,
                "SELECT * FROM table /* foo='bar',baz='qux' */;",
                id='append_semicolon',
            ),
            pytest.param(
                'SELECT * FROM table ;\n',
                False,
                "SELECT * FROM table /* foo='bar',baz='qux' */;",
                id='append_semicolon_with_whitespace',
            ),
            pytest.param('', True, '', id='empty_sql'),
        ],
    )
    def test_add_sql_comment(self, sql: str, prepand: bool, expected: str):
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
                'SELECT 1; -- trailing note',
                "SELECT 1 /* foo='bar' */; -- trailing note",
                id='semicolon-before-line-comment',
            ),
            pytest.param(
                'SELECT 1 -- note\n;',
                "SELECT 1 -- note\n/* foo='bar' */;",
                id='line-comment-before-semicolon',
            ),
            pytest.param(
                'SELECT 1 -- first\n; -- second',
                "SELECT 1 -- first\n/* foo='bar' */; -- second",
                id='line-comment-before-and-after-semicolon',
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
                'SELECT "o\'reilly" FROM t -- real comment',
                'SELECT "o\'reilly" FROM t -- real comment\n/* foo=\'bar\' */',
                id='apostrophe-inside-double-quoted-identifier',
            ),
            pytest.param(
                'SELECT "a""b--c" FROM t;',
                'SELECT "a""b--c" FROM t /* foo=\'bar\' */;',
                id='dashes-inside-double-quoted-identifier',
            ),
            pytest.param(
                "SELECT $$don't$$ -- real comment",
                "SELECT $$don't$$ -- real comment\n/* foo='bar' */",
                id='apostrophe-inside-dollar-quoted-string',
            ),
            pytest.param(
                'SELECT $tag$ -- not a comment $tag$;',
                "SELECT $tag$ -- not a comment $tag$ /* foo='bar' */;",
                id='dashes-inside-tagged-dollar-quoted-string',
            ),
            pytest.param(
                'SELECT $1 + $2 -- trailing note',
                "SELECT $1 + $2 -- trailing note\n/* foo='bar' */",
                id='positional-params-not-dollar-quotes',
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
    def test_add_sql_comment_append_handles_line_comments(self, sql: str, expected: str):
        assert add_sql_comment(sql, False, foo='bar') == expected

    @pytest.mark.parametrize(
        'sql,comment,prepend,ignore_query_metric,expected',
        [
            pytest.param(
                'SELECT 1',
                AGENT_SERVICE_COMMENT,
                True,
                False,
                f'{AGENT_SERVICE_COMMENT} SELECT 1',
                id='prepend-default',
            ),
            pytest.param(
                'SELECT 1',
                AGENT_SERVICE_COMMENT,
                True,
                True,
                f'{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT} SELECT 1',
                id='prepend-with-ddignore',
            ),
            pytest.param(
                'SELECT 1',
                AGENT_SERVICE_COMMENT,
                False,
                False,
                f'SELECT 1 {AGENT_SERVICE_COMMENT}',
                id='append-default',
            ),
            pytest.param(
                'SELECT 1',
                AGENT_SERVICE_COMMENT,
                False,
                True,
                f'SELECT 1 {AGENT_SERVICE_COMMENT} {DDIGNORE_COMMENT}',
                id='append-with-ddignore',
            ),
            pytest.param(
                'SELECT 1;\n',
                AGENT_SERVICE_COMMENT,
                False,
                True,
                f'SELECT 1 {AGENT_SERVICE_COMMENT} {DDIGNORE_COMMENT};',
                id='append-with-ddignore-before-semicolon',
            ),
            pytest.param(
                'SELECT 1 -- note',
                AGENT_SERVICE_COMMENT,
                False,
                True,
                f'SELECT 1 -- note\n{AGENT_SERVICE_COMMENT} {DDIGNORE_COMMENT}',
                id='append-with-ddignore-after-line-comment',
            ),
            pytest.param(
                '\n/* DDIGNORE */\nSELECT 1',
                AGENT_SERVICE_COMMENT,
                True,
                False,
                f'{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT} SELECT 1',
                id='prepend-preserves-leading-ddignore-first',
            ),
            pytest.param(
                '/* DDIGNORE */ SELECT 1',
                AGENT_SERVICE_COMMENT,
                True,
                True,
                f'{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT} SELECT 1',
                id='prepend-deduplicates-ddignore',
            ),
            pytest.param(
                '\n/* DDIGNORE */\nSELECT 1;',
                AGENT_SERVICE_COMMENT,
                False,
                False,
                f'SELECT 1 {AGENT_SERVICE_COMMENT} {DDIGNORE_COMMENT};',
                id='append-moves-leading-ddignore-to-end',
            ),
            pytest.param(
                '/* DDIGNORE */',
                AGENT_SERVICE_COMMENT,
                True,
                False,
                f'{DDIGNORE_COMMENT} {AGENT_SERVICE_COMMENT}',
                id='prepend-ddignore-only',
            ),
            pytest.param(
                '/* DDIGNORE */',
                AGENT_SERVICE_COMMENT,
                False,
                False,
                f'{AGENT_SERVICE_COMMENT} {DDIGNORE_COMMENT}',
                id='append-ddignore-only',
            ),
            pytest.param(
                'SELECT 1;',
                '',
                False,
                True,
                f'SELECT 1 {DDIGNORE_COMMENT};',
                id='append-ddignore-without-comment',
            ),
            pytest.param(
                'SELECT 1',
                '',
                True,
                False,
                'SELECT 1',
                id='noop-empty-comment',
            ),
        ],
    )
    def test_apply_sql_comment(
        self,
        sql: str,
        comment: str,
        prepend: bool,
        ignore_query_metric: bool,
        expected: str,
    ):
        assert apply_sql_comment(sql, comment, prepend=prepend, ignore_query_metric=ignore_query_metric) == expected

    def test_apply_sql_comment_passes_through_non_string(self):
        composable = object()
        assert apply_sql_comment(composable) is composable
