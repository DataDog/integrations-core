# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Iterator
from contextlib import contextmanager
from subprocess import run

import ibm_db
import pytest

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.ibm_db2 import IbmDb2Check, execution_plans
from datadog_checks.ibm_db2.connection import Db2Connection

from .common import DB2_CONTAINER_NAME

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures('dd_environment')]
SCHEMA = 'DATADOG'
TABLE = 'DBM_PLAN_ITEMS'


@contextmanager
def _cursor(conn: Db2Connection, sql: str, *params: object) -> Iterator:
    stmt = ibm_db.prepare(conn.ensure_connected(), sql)
    try:
        ibm_db.execute(stmt, params)
        yield stmt
    finally:
        ibm_db.free_stmt(stmt)


def _execute(conn: Db2Connection, sql: str, *params: object) -> None:
    with _cursor(conn, sql, *params):
        pass


def _rows(conn: Db2Connection, sql: str, *params: object) -> list[tuple]:
    with _cursor(conn, sql, *params) as stmt:
        result = []
        while (row := ibm_db.fetch_tuple(stmt)) is not False:
            result.append(row)
        return result


def _cached_section(conn: Db2Connection, sql: str) -> tuple[bytes, int, int]:
    _rows(conn, sql)
    stmt = """
        SELECT EXECUTABLE_ID, MEMBER, PLANID
        FROM TABLE(SYSPROC.MON_GET_PKG_CACHE_STMT(NULL, NULL, NULL, -1))
        WHERE CAST(STMT_TEXT AS VARCHAR(2048)) = ?
        FETCH FIRST ROW ONLY
    """
    (section,) = _rows(conn, stmt, sql)
    return section


def _assert_empty_explain_tables(conn: Db2Connection) -> None:
    for (table,) in _rows(conn, 'SELECT TABNAME FROM SYSCAT.TABLES WHERE TABSCHEMA = ?', SCHEMA):
        assert _rows(conn, f'SELECT COUNT(*) FROM {SCHEMA}.{table}') == [(0,)], table


@pytest.fixture
def plan_db(instance: dict) -> Iterator[tuple[Db2Connection, Db2Connection]]:
    check = IbmDb2Check('ibm_db2', {}, [instance])
    owner = Db2Connection(check, check._config)
    plan = Db2Connection(check, check._config, autocommit=False, query_timeout=10)
    try:
        _execute(owner, f"CALL SYSPROC.SYSINSTALLOBJECTS('EXPLAIN', 'C', CAST(NULL AS VARCHAR(128)), '{SCHEMA}')")
        try:
            _execute(owner, f'CREATE TABLE {TABLE} (ID INTEGER NOT NULL, PAYLOAD VARCHAR(100))')
            try:
                _execute(
                    owner,
                    f'INSERT INTO {TABLE} SELECT ROW_NUMBER() OVER(), REPEAT(CHR(65), 100) '
                    'FROM SYSCAT.COLUMNS A, (VALUES (1), (2), (3), (4)) B(N)',
                )
                _runstats(owner)
                yield owner, plan
            finally:
                _execute(owner, f'DROP TABLE {TABLE}')
        finally:
            plan.close()
            _execute(owner, f"CALL SYSPROC.SYSINSTALLOBJECTS('EXPLAIN', 'D', CAST(NULL AS VARCHAR(128)), '{SCHEMA}')")
    finally:
        owner.close()


def _runstats(conn: Db2Connection) -> None:
    _execute(
        conn, f"CALL SYSPROC.ADMIN_CMD('RUNSTATS ON TABLE DB2INST1.{TABLE} WITH DISTRIBUTION AND DETAILED INDEXES ALL')"
    )


def _operator_types(plan: dict) -> list[str]:
    return [operator['operator_type'].strip() for operator in plan['operators']]


def test_read_section_plan_uses_cached_plan_and_rolls_back(plan_db: tuple[Db2Connection, Db2Connection]):
    owner, plan_conn = plan_db
    query = f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 7'
    section, member, planid = _cached_section(owner, query)
    _, _, literal_planid = _cached_section(owner, f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 8')
    assert planid is not None and planid == literal_planid

    plan = execution_plans.read_section_plan(plan_conn, section, member, SCHEMA, 10)
    assert _operator_types(plan) == ['RETURN', 'TBSCAN']
    assert plan['explain_level'] == 'S'
    assert plan['total_cost'] > 0
    _assert_empty_explain_tables(plan_conn)

    _execute(owner, f'CREATE INDEX DBM_PLAN_ITEMS_IDX ON {TABLE} (ID)')
    _runstats(owner)
    _execute(owner, 'FLUSH PACKAGE CACHE DYNAMIC')
    indexed_section, member, indexed_planid = _cached_section(owner, query)
    assert indexed_section != section
    assert indexed_planid is not None and indexed_planid != planid
    indexed_plan = execution_plans.read_section_plan(plan_conn, indexed_section, member, SCHEMA, 10)
    assert _operator_types(indexed_plan) == ['RETURN', 'FETCH', 'IXSCAN']
    assert {'DBM_PLAN_ITEMS', 'DBM_PLAN_ITEMS_IDX'} <= {obj['object_name'] for obj in indexed_plan['objects']}
    _assert_empty_explain_tables(plan_conn)

    join = f'SELECT A.PAYLOAD FROM {TABLE} A JOIN {TABLE} B ON A.ID = B.ID'
    section, member, _ = _cached_section(owner, join)
    join_plan = execution_plans.read_section_plan(plan_conn, section, member, SCHEMA, 10)
    assert any(typ.endswith('JOIN') for typ in _operator_types(join_plan))
    _assert_empty_explain_tables(plan_conn)


def test_read_section_plan_rejects_autocommit(plan_db: tuple[Db2Connection, Db2Connection]):
    owner, _ = plan_db
    section, member, _ = _cached_section(owner, f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 7')

    with pytest.raises(ValueError, match='autocommit to be off'):
        execution_plans.read_section_plan(owner, section, member, SCHEMA, 10)
    _assert_empty_explain_tables(owner)


def test_failed_explain_read_rolls_back(plan_db: tuple[Db2Connection, Db2Connection], monkeypatch: pytest.MonkeyPatch):
    owner, plan_conn = plan_db
    section, member, _ = _cached_section(owner, f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 7')

    def fail_read(*args: object, **kwargs: object) -> None:
        assert _rows(plan_conn, f'SELECT COUNT(*) FROM {SCHEMA}.EXPLAIN_INSTANCE') == [(1,)]
        raise RuntimeError('explain table read failed')

    monkeypatch.setattr(execution_plans, '_read_explain_rows', fail_read)
    with pytest.raises(RuntimeError, match='explain table read failed'):
        execution_plans.read_section_plan(plan_conn, section, member, SCHEMA, 10)
    _assert_empty_explain_tables(plan_conn)


def test_explain_procedure_times_out_and_recovers(instance: dict, plan_db: tuple[Db2Connection, Db2Connection]):
    owner, _ = plan_db
    section, member, _ = _cached_section(owner, f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 7')
    check = IbmDb2Check('ibm_db2', {}, [instance])
    plan = Db2Connection(check, check._config, autocommit=False, query_timeout=2)
    holder = Db2Connection(check, check._config, autocommit=False)
    try:
        # The server lock timeout is a backstop. SQLCODE -952 must come from the earlier CLI cancellation.
        _execute(plan, 'SET CURRENT LOCK TIMEOUT 8')
        _execute(holder, f'LOCK TABLE {SCHEMA}.EXPLAIN_INSTANCE IN EXCLUSIVE MODE')
        try:
            with pytest.raises(execution_plans.PlanReadError) as failure:
                execution_plans.read_section_plan(plan, section, member, SCHEMA, 2)
            assert failure.value.object_name == 'SYSPROC.EXPLAIN_FROM_SECTION'
            assert (failure.value.sqlcode, failure.value.sqlstate) == (-952, '57014')
        finally:
            holder.close()
        _assert_empty_explain_tables(plan)
        assert execution_plans.read_section_plan(plan, section, member, SCHEMA, 2)['operators']
        _assert_empty_explain_tables(plan)
    finally:
        plan.close()


def test_explain_row_budget_is_shared_and_rolls_back(
    plan_db: tuple[Db2Connection, Db2Connection], monkeypatch: pytest.MonkeyPatch
):
    owner, plan = plan_db
    section, member, _ = _cached_section(owner, f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 7')

    # The instance, statement, and two operators fit individually. Their combined rows do not.
    with monkeypatch.context() as patch:
        patch.setattr(execution_plans, 'MAX_PLAN_ROWS', 3)
        with pytest.raises(execution_plans.PlanTooLarge):
            execution_plans.read_section_plan(plan, section, member, SCHEMA, 10)
    _assert_empty_explain_tables(plan)
    assert execution_plans.read_section_plan(plan, section, member, SCHEMA, 10)['operators']


@pytest.fixture
def monitoring_instance(instance: dict, plan_db: tuple[Db2Connection, Db2Connection]) -> dict:
    owner, _ = plan_db
    user = 'ddplanmon'
    run(
        ['docker', 'exec', DB2_CONTAINER_NAME, 'sh', '-c', f'id {user} >/dev/null 2>&1 || useradd -m {user}'],
        check=True,
    )
    run(
        ['docker', 'exec', '-i', DB2_CONTAINER_NAME, 'chpasswd'],
        input=f'{user}:{instance["password"]}\n',
        text=True,
        check=True,
    )
    for grant in (
        f'GRANT CONNECT ON DATABASE TO USER {user}',
        f'GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_PKG_CACHE_STMT TO USER {user}',
        f'GRANT EXECUTE ON PROCEDURE SYSPROC.EXPLAIN_FROM_SECTION TO USER {user}',
    ):
        _execute(owner, grant)
    for (table,) in _rows(owner, 'SELECT TABNAME FROM SYSCAT.TABLES WHERE TABSCHEMA = ?', SCHEMA):
        _execute(owner, f'GRANT INSERT ON TABLE {SCHEMA}.{table} TO USER {user}')
    # Match the documented permissions so an added read cannot silently widen the grant.
    for table in (
        'EXPLAIN_INSTANCE',
        'EXPLAIN_STATEMENT',
        'EXPLAIN_OPERATOR',
        'EXPLAIN_STREAM',
        'EXPLAIN_ARGUMENT',
        'EXPLAIN_PREDICATE',
        'EXPLAIN_OBJECT',
    ):
        _execute(owner, f'GRANT SELECT ON TABLE {SCHEMA}.{table} TO USER {user}')
    return {**instance, 'dbm': True, 'username': user, 'execution_plans': {'enabled': True, 'explain_schema': SCHEMA}}


def _collect_app_metrics(aggregator: AggregatorStub) -> list[dict]:
    return [
        row
        for event in aggregator.get_event_platform_events('dbm-metrics')
        for row in event['ibm_db2_rows']
        if TABLE in row['query']
    ]


@pytest.mark.usefixtures('supported_plan_agent')
def test_restricted_user_collects_cached_plan(
    monitoring_instance: dict, plan_db: tuple[Db2Connection, Db2Connection], aggregator: AggregatorStub
):
    owner, _ = plan_db
    check = IbmDb2Check('ibm_db2', {}, [monitoring_instance])
    job = check._query_metrics
    restricted = Db2Connection(check, check._config)
    try:
        with pytest.raises(Exception, match='SQLCODE=-551'):
            _rows(restricted, f'SELECT ID FROM DB2INST1.{TABLE}')
        sql = f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 7'
        section, member, planid = _cached_section(owner, sql)
        job.run_job()
        assert not aggregator.get_event_platform_events('dbm-samples')
        _rows(owner, sql)
        job.run_job()

        (query_metrics,) = _collect_app_metrics(aggregator)
        (event,) = (
            event
            for event in aggregator.get_event_platform_events('dbm-samples')
            if event['dbm_type'] == 'plan' and event['db']['query_signature'] == query_metrics['query_signature']
        )
        assert event['db']['statement'] == query_metrics['query']
        assert event['ibm_db2'] == {'member': member, 'executable_id': section.hex(), 'planid': planid}
        assert event['db']['plan']['signature'] == format(planid % 2**64, 'x')
        assert _operator_types(event['db']['plan']['definition']) == ['RETURN', 'TBSCAN']
        _assert_empty_explain_tables(owner)
    finally:
        restricted.close()
        job.shutdown()


@pytest.mark.usefixtures('supported_plan_agent', 'plan_db')
def test_internal_metrics_leave_plan_attempts_for_custom_sql(instance: dict, aggregator: AggregatorStub):
    check = IbmDb2Check(
        'ibm_db2', {}, [{**instance, 'dbm': True, 'execution_plans': {'enabled': True, 'explain_schema': SCHEMA}}]
    )
    job = check._query_metrics
    custom_query = 'SELECT TOTAL_CONNECTIONS AS CUSTOM_CONNECTION_COUNT FROM TABLE(MON_GET_INSTANCE(-1))'
    try:
        check._connection.ensure_connected()
        for _ in range(2):
            for collect in check._query_methods:
                collect()
            assert list(check._connection.iter_rows(custom_query, ibm_db.fetch_tuple))
            job.run_job()

        (metric_query,) = (
            row['query']
            for event in aggregator.get_event_platform_events('dbm-metrics')
            for row in event['ibm_db2_rows']
            if 'MON_GET_' in row['query'].upper()
        )
        assert 'CUSTOM_CONNECTION_COUNT' in metric_query.upper()
        assert [
            event['db']['statement']
            for event in aggregator.get_event_platform_events('dbm-samples')
            if event['dbm_type'] == 'plan'
        ] == [metric_query]
    finally:
        check.shutdown()
        job.shutdown()


@pytest.mark.usefixtures('supported_plan_agent')
@pytest.mark.parametrize('missing', ['tables', 'execute'])
def test_plan_setup_errors_keep_metrics_running(
    missing: str,
    monitoring_instance: dict,
    plan_db: tuple[Db2Connection, Db2Connection],
    aggregator: AggregatorStub,
    caplog: pytest.LogCaptureFixture,
):
    owner, _ = plan_db
    if missing == 'tables':
        monitoring_instance['execution_plans']['explain_schema'] = 'DDNOEXPL'
    else:
        _execute(
            owner,
            'REVOKE EXECUTE ON PROCEDURE SYSPROC.EXPLAIN_FROM_SECTION FROM USER ddplanmon RESTRICT',
        )
    job = IbmDb2Check('ibm_db2', {}, [monitoring_instance])._query_metrics
    try:
        sql = f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 7'
        _rows(owner, sql)
        job.run_job()
        for _ in range(2):
            _rows(owner, sql)
            job.run_job()
        assert sum(row['count'] for row in _collect_app_metrics(aggregator)) == 2
        assert not [
            event for event in aggregator.get_event_platform_events('dbm-samples') if event['dbm_type'] == 'plan'
        ]
        (warning,) = [record.message for record in caplog.records if 'execution plan setup failed' in record.message]
        assert 'EXPLAIN_FROM_SECTION' in warning
        expected_codes = ('-219',) if missing == 'tables' else ('-551', '-440')
        assert any(f'SQLCODE={code}' in warning for code in expected_codes)
        _assert_empty_explain_tables(owner)
    finally:
        job.shutdown()


def test_evicted_section_returns_sql20501(plan_db: tuple[Db2Connection, Db2Connection]):
    owner, connection = plan_db
    section, member, _ = _cached_section(owner, f'SELECT PAYLOAD FROM {TABLE} WHERE ID = 7')
    _execute(owner, 'FLUSH PACKAGE CACHE DYNAMIC')
    with pytest.raises(execution_plans.PlanReadError) as failure:
        execution_plans.read_section_plan(connection, section, member, SCHEMA, 10)
    assert failure.value.sqlcode == -20501
    _assert_empty_explain_tables(owner)
