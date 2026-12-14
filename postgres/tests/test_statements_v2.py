# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Unit tests for PostgresStatementMetricsV2.

The diffing and caching primitives it builds on are covered in
``datadog_checks_base/tests/base/utils/db/query_metrics/``; what belongs here is the Postgres
specifics layered on top and the wiring between them.
"""

import json
import re
from unittest import mock

import psycopg
import pytest
from psycopg.adapt import Transformer

from datadog_checks.base.utils.db.query_metrics import ObfuscationResult, TextKind
from datadog_checks.postgres import PostgreSql
from datadog_checks.postgres.config import build_config
from datadog_checks.postgres.statements import (
    PG_STAT_STATEMENTS_TIMING_COLUMNS,
    PG_STAT_STATEMENTS_TIMING_COLUMNS_LT_17,
)
from datadog_checks.postgres.statements_v2 import (
    DEFAULT_PGSS_MAX,
    LIGHTWEIGHT_DESIRED_COLUMNS,
    QUERY_TEXT_FETCH,
    QUERY_TEXT_FETCH_MAX_BACKOFF,
    PostgresStatementMetricsV2,
    classify_query_text,
)
from datadog_checks.postgres.version_utils import PostgresVersion


@pytest.mark.parametrize(
    "text, expected_kind",
    [
        pytest.param('/* DDIGNORE */ SELECT secret', TextKind.EXCLUDED, id='ddignore'),
        pytest.param('<insufficient privilege>', TextKind.UNAVAILABLE, id='insufficient_privilege'),
        pytest.param('SELECT city FROM persons', TextKind.STATEMENT, id='ordinary_statement'),
    ],
)
def test_classify_query_text(text, expected_kind):
    """The kind a text maps to decides whether the resolver ever asks for that key again: EXCLUDED is
    a permanent verdict, UNAVAILABLE is retried. The shared resolver's own tests classify with a
    stand-in, so this mapping is only pinned here.
    """
    assert classify_query_text(text) is expected_kind


class TestPostgresStatementMetricsV2:
    """Unit tests for PostgresStatementMetricsV2 methods that do not require a live DB."""

    def _make(self, **overrides) -> PostgresStatementMetricsV2:
        """Construct a PostgresStatementMetricsV2 using a real InstanceConfig and a mock check."""
        outer_check = PostgreSql('postgres', {}, [{"host": "host", "username": "user"}])
        config, _ = build_config(outer_check)

        mock_check = mock.MagicMock()
        mock_check.version = PostgresVersion(16, 0, 0)
        mock_check.pg_settings = {}
        mock_check.reported_hostname = 'test.host'
        mock_check._get_debug_tags.return_value = []

        v2 = PostgresStatementMetricsV2(mock_check, config)
        v2._log = mock.MagicMock()  # replace module logger so tests can assert on warnings
        v2.tags = []
        v2._tags_no_db = []

        for key, val in overrides.items():
            setattr(v2, key, val)

        return v2

    # --- payload batching ---

    def test_payload_single_batch(self):
        """Rows that fit within batch_max_content_size are returned as one payload."""
        v2 = self._make()
        wrapper = {'host': 'h', 'timestamp': 0, 'tags': []}
        rows = [{'query': 'SELECT 1', 'calls': 1}]
        payloads = v2._get_query_metrics_payloads(wrapper, rows)
        assert len(payloads) == 1
        assert json.loads(payloads[0])['postgres_rows'] == rows

    def test_payload_splits_when_too_large(self):
        """A batch exceeding batch_max_content_size is binary-split until each chunk fits."""
        v2 = self._make(batch_max_content_size=200)
        wrapper = {'host': 'h', 'timestamp': 0, 'tags': []}
        rows = [{'query': 'SELECT ' + 'x' * 50, 'calls': i} for i in range(10)]
        payloads = v2._get_query_metrics_payloads(wrapper, rows)
        assert len(payloads) > 1
        all_rows = [r for p in payloads for r in json.loads(p)['postgres_rows']]
        assert sorted(r['calls'] for r in all_rows) == list(range(10))

    def test_payload_drops_single_oversized_row(self):
        """A single row whose serialized size exceeds the limit is dropped with a warning."""
        v2 = self._make(batch_max_content_size=10)
        wrapper = {'host': 'h', 'timestamp': 0, 'tags': []}
        rows = [{'query': 'SELECT ' + 'x' * 100, 'calls': 1}]
        payloads = v2._get_query_metrics_payloads(wrapper, rows)
        assert payloads == []
        v2._log.warning.assert_called_once()
        assert 'dropped' in v2._log.warning.call_args[0][0].lower()

    # --- resolver wiring ---

    def test_resolve_obfuscations_applies_the_postgres_classifier(self):
        """The collector hands its own fetcher and classifier to the shared resolver.

        One call covering both a sentinel and an ordinary statement shows the classifier reaching the
        resolver per key; how each kind is then cached or retried belongs to the resolver's own tests.
        """
        v2 = self._make()
        bad_key = (1, 1, 1)
        good_key = (2, 1, 1)
        keys = {bad_key, good_key}
        with mock.patch.object(
            v2,
            '_fetch_query_texts',
            return_value={bad_key: '<insufficient privilege>', good_key: 'SELECT 1'},
        ):
            result = v2._resolve_obfuscations(keys, keys)
        assert bad_key not in result
        assert good_key in result

    # --- text fetch statement identity ---

    @pytest.mark.parametrize(
        "keys",
        [
            pytest.param({(1, 5, 10)}, id='small_ids'),
            pytest.param({(-6_000_000_000_000_000_000, 16384, 16389), (7, 40000, 16389)}, id='dbid_above_int2'),
            pytest.param({(7, 5, 40000)}, id='userid_above_int2'),
            pytest.param({(7, 3_000_000_000, 3_000_000_001)}, id='oids_above_int4'),
        ],
    )
    def test_fetch_query_texts_statement_does_not_vary_with_key_values(self, keys):
        """The text fetch must reach pg_stat_statements as one statement whatever ids it carries.

        The cursor binds client-side, and psycopg types an integer list by the largest value in it
        (int2[], int4[], or int8[]). That cast is part of the text Postgres records, so a type that
        follows the data splits the Agent's own query into several query signatures, one per
        combination of id widths.
        """
        v2 = self._make()
        baseline = self._rendered_text_fetch(v2, {(1, 5, 10)})
        assert self._rendered_text_fetch(v2, keys) == baseline

    @staticmethod
    def _rendered_text_fetch(v2: PostgresStatementMetricsV2, keys: set) -> str:
        """The SQL `_fetch_query_texts` sends, as ClientCursor renders it, with array contents masked."""
        with mock.patch.object(v2, '_execute_query', return_value=([], None)) as execute:
            v2._fetch_query_texts(keys)
        literals = tuple(Transformer().as_literal(param).decode() for param in execute.call_args.kwargs['params'])
        return re.sub(r"'\{[^}]*\}'", '?', QUERY_TEXT_FETCH % literals)

    # --- text fetch backoff ---

    TIMEOUT = psycopg.errors.QueryCanceled('canceling statement due to statement timeout')

    @staticmethod
    def _run_collections(v2: PostgresStatementMetricsV2, outcomes, collections: int) -> tuple[list[int], list[int]]:
        """Resolve one never-cached key per collection, for *collections* collections.

        *outcomes* yields what each text fetch that reaches Postgres does: an exception to raise or the
        rows to return. Returns the collections in which a fetch reached Postgres, and those in which
        a check warning was raised.
        """
        current = [0]
        executed, warned = [], []

        def execute(*_args, **_kwargs):
            executed.append(current[0])
            outcome = next(outcomes)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome, None

        with mock.patch.object(v2, '_execute_query', side_effect=execute):
            for current[0] in range(collections):
                warnings_before = v2._check.warning.call_count
                key = {(current[0], 1, 1)}
                v2._resolve_obfuscations(key, key)
                if v2._check.warning.call_count > warnings_before:
                    warned.append(current[0])
        return executed, warned

    def test_text_fetch_failures_double_the_wait_up_to_the_cap(self):
        """A fetch that keeps failing is retried with a doubling wait, never more than an hour apart.

        Without this the fetch, which loads the whole pg_stat_statements text file however few keys it
        asks for, is repeated every collection for as long as it fails (SDBM-3143).
        """
        v2 = self._make()
        cap = int(QUERY_TEXT_FETCH_MAX_BACKOFF // v2._metrics_collection_interval)
        always_fails = iter(lambda: self.TIMEOUT, None)
        executed, _ = self._run_collections(v2, always_fails, collections=4 * cap)

        gaps = [later - earlier for earlier, later in zip(executed, executed[1:])]
        doubling = [2**n for n in range(len(gaps)) if 2**n < cap]
        capped = [cap] * (len(gaps) - len(doubling))
        assert capped
        assert gaps == doubling + capped

    def test_text_fetch_success_resets_the_backoff(self):
        """After a fetch succeeds, the next failure waits one collection again rather than the last wait."""
        v2 = self._make()
        success = [{'queryid': 1, 'dbid': 1, 'userid': 1, 'query': 'SELECT 1'}]
        outcomes = iter([self.TIMEOUT, self.TIMEOUT, self.TIMEOUT, success, self.TIMEOUT, success])
        executed, _ = self._run_collections(v2, outcomes, collections=10)

        # Failures in collections 0, 1 and 3 and a success in 7; the failure in 8 is retried in 9.
        assert executed == [0, 1, 3, 7, 8, 9]

    def test_text_fetch_with_only_null_texts_counts_as_a_failure(self):
        """pg_stat_statements returns NULL for every text instead of raising when it cannot load its text
        file, so that outcome must back off like an error does.
        """
        v2 = self._make()
        null_texts = [{'queryid': 1, 'dbid': 1, 'userid': 1, 'query': None}]
        executed, _ = self._run_collections(v2, iter([null_texts, null_texts]), collections=3)

        # The second NULL result doubles the wait, so collection 2 skips the fetch.
        assert executed == [0, 1]

    def test_text_fetch_failure_warns_in_agent_status_while_repeated(self):
        """Repeated failures raise a check warning on every collection until a fetch succeeds.

        Check warnings only show in the Agent status page for the run that raised them, so the warning
        must outlast the failure that started it; a single failure is common and harmless and stays a
        log line.
        """
        v2 = self._make()
        success = [{'queryid': 1, 'dbid': 1, 'userid': 1, 'query': 'SELECT 1'}]
        outcomes = iter([self.TIMEOUT, self.TIMEOUT, success, success])
        executed, warned = self._run_collections(v2, outcomes, collections=5)

        # Failures in 0 and 1, then a two-collection wait before the successes in 3 and 4.
        assert executed == [0, 1, 3, 4]
        assert warned == [1, 2]

    # --- execute query cancel event ---

    def test_execute_query_raises_when_cancelled(self):
        """Setting the cancel event causes _execute_query to raise before touching the DB."""
        v2 = self._make()
        v2._cancel_event.set()
        with pytest.raises(Exception, match='[Cc]ancelled'):
            v2._execute_query('SELECT 1')
        v2._check._get_main_db.assert_not_called()

    # --- dealloc pre-V14 early return ---

    def test_emit_dealloc_skipped_before_v14(self):
        """_emit_pg_stat_statements_dealloc returns early for PG < 14."""
        v2 = self._make()
        v2._check.version = PostgresVersion(13, 9, 0)
        v2._emit_pg_stat_statements_dealloc()
        v2._check.monotonic_count.assert_not_called()
        v2._check._get_main_db.assert_not_called()

    # --- sync cache sizes ---

    @pytest.mark.parametrize(
        "pg_setting, initial_maxsize, expected_maxsize",
        [
            pytest.param('2000', DEFAULT_PGSS_MAX, 2000, id='resizes_on_change'),
            pytest.param(str(DEFAULT_PGSS_MAX), DEFAULT_PGSS_MAX, DEFAULT_PGSS_MAX, id='unchanged_when_equal'),
            pytest.param(None, 9999, DEFAULT_PGSS_MAX, id='uses_default_when_absent'),
        ],
    )
    def test_sync_cache_sizes(self, pg_setting, initial_maxsize, expected_maxsize):
        """_sync_cache_sizes reconciles the cache bound with the live pg_stat_statements.max setting."""
        v2 = self._make()
        v2._check.pg_settings = {'pg_stat_statements.max': pg_setting} if pg_setting is not None else {}
        v2._obfuscation_lookup.maxsize = initial_maxsize
        v2._sync_cache_sizes()
        assert v2._obfuscation_lookup.maxsize == expected_maxsize

    # --- zero-derivative short-circuit ---

    def test_collect_metrics_rows_returns_empty_for_unchanged_snapshot(self):
        """When snapshot rows are present but no counter changed, _collect_metrics_rows returns []."""
        v2 = self._make()
        snapshot = [{'queryid': 1, 'dbid': 1, 'userid': 1, 'datname': 'db', 'rolname': 'r', 'calls': 10}]

        with (
            mock.patch.object(v2, '_emit_pg_stat_statements_metrics'),
            mock.patch.object(v2, '_emit_pg_stat_statements_dealloc'),
            mock.patch.object(v2, '_emit_pg_stat_statements_max_warning'),
            mock.patch.object(v2, '_sync_cache_sizes'),
            mock.patch.object(v2, '_load_lightweight_snapshot', return_value=snapshot),
        ):
            # The two calls return nothing for different reasons: the first has no baseline to diff
            # against yet, and the second diffs an identical snapshot.
            assert v2._collect_metrics_rows() == []
            assert v2._collect_metrics_rows() == []

        gauge_names = [c[0][0] for c in v2._check.gauge.call_args_list]

        derivative_gauge_calls = [
            c
            for c in v2._check.gauge.call_args_list
            if c[0][0] == 'dd.postgres.statement_metrics.delta.derivative_rows'
        ]
        assert all(c[0][1] == 0 for c in derivative_gauge_calls)

        # Resolution still ran, which is what prunes cache entries for statements that have left
        # pg_stat_statements; skipping it on quiet cycles would let the cache grow unbounded.
        assert gauge_names.count('dd.postgres.statement_metrics.lookup.dropped') == 2

    # --- non-monotonic statistics ---

    def test_collect_metrics_rows_keeps_row_when_min_plan_time_decreases(self):
        """A drop in min_plan_time must not discard the row.

        min_plan_time, max_plan_time and mean_plan_time are summary statistics rather than
        cumulative counters, so they move in both directions during normal operation: one faster
        execution lowers min_plan_time while calls keeps climbing. Treating a decrease as a counter
        reset silently drops the whole interval for that statement, losing calls, rows and timing.
        """
        v2 = self._make()

        def snapshot(calls, min_plan_time):
            return [
                {
                    'queryid': 1,
                    'dbid': 1,
                    'userid': 1,
                    'datname': 'db',
                    'rolname': 'r',
                    'calls': calls,
                    'total_exec_time': calls * 10.0,
                    'min_plan_time': min_plan_time,
                }
            ]

        obfuscation = ObfuscationResult(
            obfuscated_query='SELECT ?',
            query_signature='sig',
            tables=None,
            commands=None,
            comments=None,
        )

        snapshots = iter([snapshot(10, 5.0), snapshot(12, 2.0)])

        with (
            mock.patch.object(v2, '_emit_pg_stat_statements_metrics'),
            mock.patch.object(v2, '_emit_pg_stat_statements_dealloc'),
            mock.patch.object(v2, '_emit_pg_stat_statements_max_warning'),
            mock.patch.object(v2, '_sync_cache_sizes'),
            mock.patch.object(v2, '_load_lightweight_snapshot', side_effect=lambda: next(snapshots)),
            mock.patch.object(v2, '_resolve_obfuscations', return_value={(1, 1, 1): obfuscation}),
        ):
            v2._collect_metrics_rows()
            rows = v2._collect_metrics_rows()

        assert len(rows) == 1
        assert rows[0]['calls'] == 2
        assert rows[0]['total_exec_time'] == pytest.approx(20.0)
        # Reported as it stands now, not as a difference: the interval did not shave 3ms off
        # anything, the fastest plan ever seen for this statement is simply now 2ms.
        assert rows[0]['min_plan_time'] == pytest.approx(2.0)

    def test_merge_by_query_signature_combines_summary_statistics(self):
        """Rows folded into one signature combine their summary statistics, rather than summing.

        Distinct pg_stat_statements entries collapse into one output row whenever they obfuscate to
        the same signature. Adding their minimums together would report a fastest plan slower than
        any plan that actually ran.
        """
        rows = [
            {
                'query_signature': 'sig',
                'datname': 'db',
                'rolname': 'r',
                'calls': 1,
                'min_plan_time': 4.0,
                'max_plan_time': 6.0,
                'mean_plan_time': 5.0,
            },
            {
                'query_signature': 'sig',
                'datname': 'db',
                'rolname': 'r',
                'calls': 3,
                'min_plan_time': 1.0,
                'max_plan_time': 2.0,
                'mean_plan_time': 1.0,
            },
        ]

        merged = PostgresStatementMetricsV2._merge_by_query_signature(rows)

        assert len(merged) == 1
        assert merged[0]['calls'] == 4
        assert merged[0]['min_plan_time'] == pytest.approx(1.0)
        assert merged[0]['max_plan_time'] == pytest.approx(6.0)
        # Weighted by each row's calls, so the three quick executions dominate the one slow one.
        assert merged[0]['mean_plan_time'] == pytest.approx(2.0)

    # --- track_io_timing column exclusion ---

    @pytest.mark.parametrize(
        "track_io_timing, timing_cols_expected",
        [
            pytest.param('on', True, id='included_when_on'),
            pytest.param('off', False, id='excluded_when_off'),
        ],
    )
    def test_load_lightweight_snapshot_timing_columns(self, track_io_timing, timing_cols_expected):
        """Timing columns are projected only when track_io_timing='on'."""
        v2 = self._make()
        v2._check.pg_settings = {'track_io_timing': track_io_timing}
        all_columns = list(
            LIGHTWEIGHT_DESIRED_COLUMNS | PG_STAT_STATEMENTS_TIMING_COLUMNS | PG_STAT_STATEMENTS_TIMING_COLUMNS_LT_17
        )
        captured: dict = {}

        def capture_execute(query, params=(), row_factory=None):
            captured['query'] = query
            return [], None

        with (
            mock.patch.object(v2, '_get_pg_stat_statements_columns', return_value=all_columns),
            mock.patch.object(v2, '_execute_query', side_effect=capture_execute),
        ):
            v2._load_lightweight_snapshot()

        assert 'query' in captured
        timing_cols = PG_STAT_STATEMENTS_TIMING_COLUMNS | PG_STAT_STATEMENTS_TIMING_COLUMNS_LT_17
        for col in timing_cols:
            if timing_cols_expected:
                assert col in captured['query'], f"{col!r} should be projected when track_io_timing=on"
            else:
                assert col not in captured['query'], f"{col!r} should be excluded when track_io_timing=off"

    @pytest.mark.parametrize(
        "dbstrict, ignore_databases, expect_template_filter",
        [
            pytest.param(False, [], True, id='non_dbstrict_empty_ignore'),
            pytest.param(False, ['rdsadmin'], True, id='non_dbstrict_with_ignore'),
            pytest.param(True, [], False, id='dbstrict_omits_template_filter'),
        ],
    )
    def test_load_lightweight_snapshot_template_filter(self, dbstrict, ignore_databases, expect_template_filter):
        """Template databases are excluded via `datistemplate IS NOT TRUE` unless `dbstrict` targets one."""
        outer_check = PostgreSql(
            'postgres',
            {},
            [{"host": "host", "username": "user", "dbstrict": dbstrict, "ignore_databases": ignore_databases}],
        )
        config, _ = build_config(outer_check)
        v2 = self._make(_config=config)
        captured: dict = {}

        def capture_execute(query, params=(), row_factory=None):
            captured['query'] = query
            captured['params'] = params
            return [], None

        with (
            mock.patch.object(v2, '_get_pg_stat_statements_columns', return_value=list(LIGHTWEIGHT_DESIRED_COLUMNS)),
            mock.patch.object(v2, '_execute_query', side_effect=capture_execute),
        ):
            v2._load_lightweight_snapshot()

        assert 'LEFT JOIN (SELECT oid, rolname FROM pg_roles OFFSET 0) AS pg_roles' in captured['query']
        assert ('AND pg_database.datistemplate IS NOT TRUE' in captured['query']) is expect_template_filter
        if dbstrict:
            assert captured['params'] == (config.dbname,)
        else:
            assert captured['params'] == tuple(ignore_databases)
