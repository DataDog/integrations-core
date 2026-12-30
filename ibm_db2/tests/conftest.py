# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import ibm_db
import pytest

from datadog_checks.base.agent import datadog_agent
from datadog_checks.dev import WaitFor, docker_run, run_command
from datadog_checks.dev.conditions import CheckDockerLogs
from datadog_checks.ibm_db2.connection import get_connection_data

from .common import COMPOSE_FILE, CONFIG, DB2_CONTAINER_NAME, DB2_VERSION, E2E_METADATA


def pytest_ignore_collect(collection_path: Path) -> bool | None:
    # Takeover changes roles; HADR environments collect only that test, even with CI's own -k filter.
    if (
        os.getenv('DB2_HADR') == 'true'
        and collection_path.name.startswith('test_')
        and collection_path.name != 'test_hadr.py'
    ):
        return True
    return None


class DbManager(object):
    def __init__(self, config):
        self.config = config
        self.db_name = config['db']

    def _run_clp(self, command: str) -> None:
        run_command(
            ['docker', 'exec', DB2_CONTAINER_NAME, 'su', '-', 'db2inst1', '-c', f'db2 -c {command}'], check=True
        )

    def initialize(self):
        self._run_clp(f'create db {self.db_name} using codeset utf-8 territory us')

        # Enable monitoring.
        for option in ('HEALTH_MON', 'DFT_MON_STMT', 'DFT_MON_LOCK', 'DFT_MON_TABLE', 'DFT_MON_BUFPOOL'):
            self._run_clp(f'update dbm cfg using {option} on')

        # Trigger a backup.
        # https://www.ibm.com/support/knowledgecenter/en/SSEPGG_11.1.0/com.ibm.db2.luw.admin.cmd.doc/doc/r0001933.html
        self._run_clp('quiesce instance db2inst1 restricted access immediate force connections')
        self._run_clp(f'deactivate db {self.db_name}')
        self._run_clp(f'backup db {self.db_name}')
        self._run_clp(f'activate db {self.db_name}')
        self._run_clp('unquiesce instance db2inst1')

    def discover_port(self) -> None:
        result = run_command(
            ['docker', 'compose', '-f', COMPOSE_FILE, 'port', 'ibm_db2', '50000'], capture='out', check=True
        )
        self.config['port'] = result.stdout.splitlines()[0].rsplit(':', 1)[1]

    def connect(self):
        config = self.config
        target, username, password = get_connection_data(
            config['db'], config['username'], config['password'], config['host'], config['port'], 'none', None, None
        )
        ibm_db.close(ibm_db.connect(target, username, password))


@pytest.fixture(scope='session')
def db2_config(dd_get_state: Callable[[str, str], str]) -> dict:
    config = deepcopy(CONFIG)
    config['port'] = dd_get_state('db2_port', config['port'])
    return config


@pytest.fixture(scope='session')
def dd_environment(db2_config, dd_get_state, dd_save_state):
    db = DbManager(db2_config)

    # TASKANA ships the instance and logs readiness after db2start; official images create it.
    ready_message = 'Database db2diag log following' if DB2_VERSION == '11.1' else r'\(\*\) Setup has completed\.'
    conditions = [
        CheckDockerLogs(COMPOSE_FILE, ready_message, attempts=60, wait=10),
        db.discover_port,
        db.initialize,
        WaitFor(db.connect),
    ]
    env_vars = {}
    if DB2_CONTAINER_NAME != 'ibm_db2' and not os.getenv('COMPOSE_PROJECT_NAME'):
        # Let docker_run reuse the project saved by a separate ddev env start.
        if not dd_get_state('docker_compose_metadata', {}).get('project_name'):
            env_vars['COMPOSE_PROJECT_NAME'] = f'ibm-db2-{uuid4().hex[:8]}'
    with docker_run(COMPOSE_FILE, conditions=conditions, attempts=2, env_vars=env_vars):
        dd_save_state('db2_port', db2_config['port'])
        yield db2_config, E2E_METADATA


@pytest.fixture
def instance(db2_config):
    return deepcopy(db2_config)


@pytest.fixture
def supported_plan_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(datadog_agent, 'get_version', lambda: '7.86.0')
