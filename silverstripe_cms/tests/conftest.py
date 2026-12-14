# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import importlib.metadata
import os
import shlex
from copy import deepcopy

import pytest

from datadog_checks.dev import docker_run

from .common import COMPOSE, INSTANCE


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


@pytest.fixture(scope='session')
def dd_environment():
    compose_file = os.path.join(COMPOSE, 'docker-compose.yaml')

    with docker_run(
        compose_file,
        log_patterns=[r'.*'],
        build=True,
        service_name='silverstripe',
        sleep=30,
    ):
        instance = INSTANCE.copy()
        yield instance, E2E_METADATA


@pytest.fixture
def instance():
    return deepcopy(INSTANCE)
