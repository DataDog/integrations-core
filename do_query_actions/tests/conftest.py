# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import importlib.metadata
import os
import shlex
from copy import deepcopy

import psycopg
import pytest

from datadog_checks.dev import WaitFor, docker_run

from . import common

HERE = os.path.dirname(os.path.abspath(__file__))


def _psycopg_c_start_commands() -> list[str]:
    """Install psycopg-c build dependencies only when the Agent lacks the required version."""
    install_commands = [
        'apt update',
        'apt install -y --no-install-recommends build-essential python3-dev libpq-dev',
    ]
    try:
        required_version = importlib.metadata.version('psycopg-c')
    except importlib.metadata.PackageNotFoundError:
        return install_commands

    check_code = (
        'import importlib.metadata, sys; sys.exit(0 if importlib.metadata.version(sys.argv[1]) == sys.argv[2] else 1)'
    )
    quoted_version = shlex.quote(required_version)
    script = (
        f'if /opt/datadog-agent/embedded/bin/python3 -c "{check_code}" psycopg-c {quoted_version} 2>/dev/null; '
        f'then echo "psycopg-c=={required_version} already installed in Agent; skipping apt build dependencies"; '
        f'else {" && ".join(install_commands)}; fi'
    )
    return [f'sh -c {shlex.quote(script)}']


E2E_METADATA = {
    'start_commands': _psycopg_c_start_commands(),
}


def connect_to_pg():
    psycopg.connect(
        host=common.POSTGRES_INSTANCE['db_identifier']['host'],
        dbname=common.POSTGRES_INSTANCE['db_identifier']['dbname'],
        user=common.POSTGRES_INSTANCE['username'],
        port=common.POSTGRES_INSTANCE['port'],
        password=common.POSTGRES_INSTANCE['password'],
    )


@pytest.fixture(scope='session')
def dd_environment():
    with docker_run(
        os.path.join(HERE, 'compose', 'docker-compose.yml'),
        conditions=[WaitFor(connect_to_pg)],
    ):
        yield deepcopy(common.POSTGRES_INSTANCE), E2E_METADATA


@pytest.fixture
def postgres_instance():
    return deepcopy(common.POSTGRES_INSTANCE)


@pytest.fixture
def multi_query_instance():
    return deepcopy(common.MULTI_QUERY_INSTANCE)


@pytest.fixture
def custom_fields_instance():
    return deepcopy(common.CUSTOM_FIELDS_INSTANCE)


@pytest.fixture
def dd_columns_instance():
    return deepcopy(common.DD_COLUMNS_INSTANCE)
