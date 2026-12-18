# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Real takeover against a disposable pair provisioned by the Linux HADR matrix.

Run `ddev --no-interactive test ibm_db2:py3.13-12.1.5.0-hadr` (or another matrix
version). The fixture uses direct container IPs and disables IBM client reroute.
The separate environment keeps the role swap away from ordinary write tests.
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from time import sleep
from uuid import uuid4
from xml.etree import ElementTree

import ibm_db
import pytest

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.dev import WaitFor, docker_run
from datadog_checks.dev.conditions import CheckDockerLogs
from datadog_checks.dev.structures import EnvVars
from datadog_checks.ibm_db2 import IbmDb2Check
from datadog_checks.ibm_db2.connection import Db2Connection
from datadog_checks.ibm_db2.query_metrics import QueryMetricsCollector

HADR_COMPOSE_FILE = str(Path(__file__).parent / 'docker' / 'docker-compose-hadr.yaml')
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != 'linux', reason='HADR tests use direct container IPs on Linux'),
    pytest.mark.skipif(os.getenv('DB2_HADR') != 'true', reason='Runs in the dedicated HADR matrix environments'),
]


def _compose(*args: str) -> str:
    return subprocess.check_output(
        ['docker', 'compose', '-f', HADR_COMPOSE_FILE, *args], stderr=subprocess.STDOUT, text=True, timeout=600
    ).strip()


def _db2(service: str, command: str) -> str:
    return _compose('exec', '-T', service, 'su', '-', 'db2inst1', '-c', command)


def _initialize_hadr() -> None:
    for service in ('primary', 'standby'):
        _db2(service, 'db2set DB2_HADR_ROS=ON && db2stop force && db2start')
    # Both containers share only the backup, not their database storage.
    _compose('exec', '-T', 'primary', 'chown', 'db2inst1:db2iadm1', '/hadr')
    _db2('primary', 'db2 create db datadog using codeset utf-8 territory us')
    _db2('primary', 'mkdir -p /tmp/hadr-archive')
    _db2('standby', 'mkdir -p /tmp/hadr-archive')
    _db2(
        'primary',
        'db2 update db cfg for datadog using LOGARCHMETH1 DISK:/tmp/hadr-archive '
        'MON_ACT_METRICS BASE MON_REQ_METRICS BASE LOGINDEXBUILD ON '
        'HADR_LOCAL_HOST primary HADR_LOCAL_SVC 55000 HADR_REMOTE_HOST standby '
        'HADR_REMOTE_SVC 55000 HADR_REMOTE_INST db2inst1 HADR_SYNCMODE SYNC HADR_TIMEOUT 30',
    )
    _db2('primary', 'db2 backup db datadog to /hadr')
    _db2('standby', 'db2 restore db datadog from /hadr without prompting')
    _db2('standby', 'db2 update db cfg for datadog using HADR_LOCAL_HOST standby HADR_REMOTE_HOST primary')
    _db2('standby', 'db2 start hadr on db datadog as standby')
    _db2('primary', 'db2 start hadr on db datadog as primary')


def _hadr_ready() -> bool:
    return all(
        re.search(r'HADR_STATE\s*=\s*PEER', _db2(service, 'db2pd -db datadog -hadr'))
        for service in ('primary', 'standby')
    )


@pytest.fixture(scope='module')
def hadr_hosts(tmp_path_factory: pytest.TempPathFactory) -> Iterator[list[str]]:
    conditions = [
        CheckDockerLogs(HADR_COMPOSE_FILE, r'\(\*\) Setup has completed\.', service=service, attempts=60, wait=10)
        for service in ('primary', 'standby')
    ]
    conditions.extend([_initialize_hadr, WaitFor(_hadr_ready, attempts=60, wait=2)])
    with docker_run(
        HADR_COMPOSE_FILE,
        conditions=conditions,
        env_vars={'COMPOSE_PROJECT_NAME': f'ibm-db2-hadr-{uuid4().hex[:8]}'},
    ):
        hosts = []
        for service in ('primary', 'standby'):
            container = _compose('ps', '-q', service)
            info = json.loads(subprocess.check_output(['docker', 'inspect', container], text=True))[0]
            hosts.append(next(iter(info['NetworkSettings']['Networks'].values()))['IPAddress'])

        for service, alternate in zip(('primary', 'standby'), reversed(hosts)):
            _db2(
                service,
                f'db2 update alternate server for database datadog using hostname {alternate} port 50000 '
                '&& db2 terminate',
            )

        config = ElementTree.Element('configuration')
        databases = ElementTree.SubElement(config, 'databases')
        for host, alternate in zip(hosts, reversed(hosts)):
            database = ElementTree.SubElement(databases, 'database', name='datadog', host=host, port='50000')
            # Connection-level balancing can change targets even when ACR is disabled.
            ElementTree.SubElement(database, 'parameter', name='connectionLevelLoadBalancing', value='false')
            acr = ElementTree.SubElement(database, 'acr')
            for name in ('enableAcr', 'enableAlternateServerListFirstConnect'):
                ElementTree.SubElement(acr, 'parameter', name=name, value='false')
            alternates = ElementTree.SubElement(acr, 'alternateserverlist')
            for name, target in (('configured', host), ('alternate', alternate)):
                ElementTree.SubElement(alternates, 'server', name=name, hostname=target, port='50000')
        ElementTree.indent(config)
        driver_path = tmp_path_factory.mktemp('db2-driver')
        ElementTree.ElementTree(config).write(driver_path / 'db2dsdriver.cfg', encoding='utf-8')
        with EnvVars({'DB2DSDRIVER_CFG_PATH': str(driver_path)}):
            yield hosts


@pytest.mark.usefixtures('supported_plan_agent')
def test_execution_plans_back_off_on_readable_standby(
    instance: dict, aggregator: AggregatorStub, hadr_hosts: list[str], caplog: pytest.LogCaptureFixture
):
    table = f'DBM_PLAN_HADR_{uuid4().hex.upper()}'
    query = f'SELECT ID FROM {table} WITH UR'

    def execute(connection: Db2Connection, sql: str) -> None:
        cursor = ibm_db.exec_immediate(connection.ensure_connected(), sql)
        ibm_db.free_stmt(cursor)

    with ExitStack() as cleanup:
        connections = []
        for host in hadr_hosts:
            config = {
                **instance,
                'dbm': True,
                'host': host,
                'port': 50000,
                'execution_plans': {'enabled': True, 'explain_schema': 'DDHADR'},
            }
            check = IbmDb2Check('ibm_db2', {}, [config])
            connection = Db2Connection(check, check._config)
            cleanup.callback(connection.close)
            cleanup.callback(check._query_metrics.shutdown)
            connections.append(connection)
        primary, standby = connections
        if re.search(r'HADR_ROLE\s*=\s*STANDBY', _db2('primary', 'db2pd -db datadog -hadr')):
            primary, standby = standby, primary
        execute(primary, "CALL SYSPROC.SYSINSTALLOBJECTS('EXPLAIN', 'C', CAST(NULL AS VARCHAR(128)), 'DDHADR')")
        execute(primary, f'CREATE TABLE {table} (ID INTEGER)')
        execute(primary, f'INSERT INTO {table} VALUES (1)')
        for attempt in range(30):
            try:
                execute(standby, query)
                break
            except Exception:
                if attempt == 29:
                    raise
                sleep(1)

        job = standby._check._query_metrics
        job.run_job()
        for _ in range(2):
            execute(standby, query)
            job.run_job()
        warnings = [record.message for record in caplog.records if 'execution plans are unavailable' in record.message]
        assert len(warnings) == 1 and 'SQLCODE=-1773' in warnings[0]
        assert not [
            event for event in aggregator.get_event_platform_events('dbm-samples') if event['dbm_type'] == 'plan'
        ]
        assert (
            sum(
                row['count']
                for payload in aggregator.get_event_platform_events('dbm-metrics')
                for row in payload['ibm_db2_rows']
                if table in row['query']
            )
            == 2
        )


def test_fixed_server_takeover(instance: dict, aggregator: AggregatorStub, hadr_hosts: list[str]):
    """Each server emits only its own executions, with stable identity across reconnect and takeover."""
    table = f'DBM_HADR_{uuid4().hex.upper()}'
    query = f'SELECT ID FROM {table} WHERE ID > 1 WITH UR'

    def execute(connection: Db2Connection, sql: str) -> list[tuple]:
        cursor = ibm_db.exec_immediate(connection.ensure_connected(), sql)
        try:
            rows = []
            if ibm_db.num_fields(cursor):
                while (row := ibm_db.fetch_tuple(cursor)) is not False:
                    rows.append(row)
            return rows
        finally:
            ibm_db.free_stmt(cursor)

    def collect(job: QueryMetricsCollector) -> int:
        aggregator.reset()
        job.run_job()
        payloads = aggregator.get_event_platform_events('dbm-metrics')
        for payload in payloads:
            assert payload['database_instance'] == job._check.database_identifier
            assert payload['host'] == job._check.reported_hostname
        return sum(
            row['count']
            for payload in payloads
            for row in payload['ibm_db2_rows']
            if table.lower() in row['query'].lower()
        )

    with ExitStack() as cleanup:
        checks = [IbmDb2Check('ibm_db2', {}, [{**instance, 'dbm': True, 'host': h, 'port': 50000}]) for h in hadr_hosts]
        jobs = [check._query_metrics for check in checks]
        connections = [Db2Connection(check, check._config) for check in checks]
        for job, connection in zip(jobs, connections):
            cleanup.callback(job.shutdown)
            cleanup.callback(connection.close)
        identities = [check.database_identifier for check in checks]
        assert len(set(identities)) == 2
        host_query = 'SELECT HOST_NAME FROM SYSIBMADM.ENV_SYS_INFO'
        servers = [execute(conn, host_query) for conn in connections]
        primary, standby = connections
        execute(primary, f'CREATE TABLE {table} (ID INTEGER)')
        execute(primary, f'INSERT INTO {table} VALUES (1), (2), (3)')
        # DDL replay can briefly interrupt readable-standby connections.
        for attempt in range(30):
            try:
                execute(standby, query)
                break
            except Exception:
                if attempt == 29:
                    raise
                sleep(1)
        execute(primary, query)
        assert [collect(job) for job in jobs] == [0, 0]
        for connection, count in zip(connections, (3, 5)):
            for _ in range(count):
                execute(connection, query)
        assert [collect(job) for job in jobs] == [3, 5]
        for connection, job in zip(connections, jobs):
            for _ in range(2):
                execute(connection, query)
            job._connection.close()
        assert [collect(job) for job in jobs] == [2, 2]
        for connection in connections:
            connection.close()
        _db2('standby', 'db2 takeover hadr on db datadog')
        for job in jobs:
            for attempt in range(30):
                try:
                    count = collect(job)
                    break
                except AssertionError:
                    raise
                except Exception:
                    if attempt == 29:
                        raise
                    sleep(1)
            assert count == 0
        assert [execute(conn, host_query) for conn in connections] == servers
        for connection in connections:
            execute(connection, query)
        for job in jobs:
            collect(job)
        for connection, count in zip(connections, (7, 11)):
            for _ in range(count):
                execute(connection, query)
        assert [collect(job) for job in jobs] == [7, 11]
        assert [check.database_identifier for check in checks] == identities
        assert [collect(job) for job in jobs] == [0, 0]
        primary.close()
        for job in jobs:
            job.shutdown()
        execute(standby, f'DROP TABLE {table}')


def test_standby_query_activity(
    instance: dict, aggregator: AggregatorStub, hadr_hosts: list[str], monkeypatch: pytest.MonkeyPatch
):
    """A readable standby emits an activity snapshot while it processes a local query."""
    # Discover the current standby since the takeover test can swap the roles.
    standby = next(
        host
        for service, host in zip(('primary', 'standby'), hadr_hosts)
        if re.search(r'HADR_ROLE\s*=\s*STANDBY', _db2(service, 'db2pd -db datadog -hadr'))
    )
    config = {**instance, 'dbm': True, 'host': standby, 'port': 50000, 'query_activity': {'enabled': True}}
    check = IbmDb2Check('ibm_db2', {}, [config])
    job = check._query_samples
    worker = Db2Connection(check, check._config)
    # Consume a result from a recursive query so it is visible in several polling intervals.
    sql = """/* DBM_STANDBY_ACTIVITY */
        WITH ITERATIONS (N, RUNNING) AS (
            SELECT 1, BIGINT(1) FROM SYSIBM.SYSDUMMY1
            UNION ALL
            SELECT N + 1, MOD(RUNNING + N, 8191) FROM ITERATIONS WHERE N < 4000000
        )
        SELECT SUM(RUNNING) FROM ITERATIONS
    """
    monkeypatch.setattr(
        'datadog_checks.base.utils.db.query_metrics.obfuscation.obfuscate_sql_with_metadata',
        lambda query, *_: {'query': 'SELECT ?', 'metadata': {'comments': ['DBM_STANDBY_ACTIVITY']}}
        if query.startswith('/* DBM_STANDBY_ACTIVITY */')
        else {'query': 'SELECT ?', 'metadata': {}},
    )

    def run_query() -> None:
        cursor = ibm_db.prepare(worker.ensure_connected(), sql, {ibm_db.SQL_ATTR_QUERY_TIMEOUT: 60})
        try:
            ibm_db.execute(cursor)
            ibm_db.fetch_tuple(cursor)
        finally:
            ibm_db.free_stmt(cursor)

    def assert_activity() -> None:
        aggregator.reset()
        job.run_job()
        (payload,) = aggregator.get_event_platform_events('dbm-activity')
        assert payload['database_instance'] == check.database_identifier
        rows = payload['ibm_db2_activity']
        assert any(row.get('dd_comments') == ['DBM_STANDBY_ACTIVITY'] and 'activity_id' in row for row in rows)
        assert not any('blocking_application_handles' in row for row in rows)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run_query)
            WaitFor(assert_activity, attempts=40, wait=0.25)()
            future.result(timeout=60)
    finally:
        job.shutdown()
        worker.close()


def test_database_resource_metrics_on_both_servers(instance: dict, aggregator: AggregatorStub, hadr_hosts: list[str]):
    instance.update(dbm=True, query_metrics={'enabled': False}, collect_schemas={'enabled': False})
    for host in hadr_hosts:
        aggregator.reset()
        config = {**instance, 'host': host, 'port': 50000}
        check = IbmDb2Check('ibm_db2', {}, [config])
        try:
            check.check(config)
            aggregator.assert_service_check(check.SERVICE_CHECK_CONNECT, status=check.OK)
            aggregator.assert_metric('ibm_db2.transaction.commits', tags=check.tags)
            aggregator.assert_metric('ibm_db2.cpu.time', tags=check.tags)
        finally:
            check.cancel()
