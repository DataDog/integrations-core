# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
from copy import deepcopy

import mock
import pymysql
import pytest

from datadog_checks.dev import TempDir, docker_run, get_here, run_command
from datadog_checks.dev.conditions import CheckDockerLogs, WaitFor
from datadog_checks.proxysql import ProxysqlCheck

from .common import (
    ALL_METRICS,
    BASIC_INSTANCE,
    BASIC_INSTANCE_TLS,
    DOCKER_HOST,
    INSTANCE_ALL_METRICS,
    INSTANCE_ALL_METRICS_STATS,
    MYSQL_DATABASE,
    MYSQL_PASS,
    MYSQL_PORT,
    MYSQL_USER,
    PGSQL_DATABASE,
    PGSQL_PASS,
    PGSQL_USER,
    PROTOCOL_CONFIG,
    PROTOCOL_TAGS,
    PROXY_ADMIN_PORT,
    PROXY_PORT,
    PROXYSQL_PROTOCOL,
    PROXYSQL_VERSION,
)


@pytest.fixture
def instance_basic():
    return deepcopy(BASIC_INSTANCE)


@pytest.fixture
def instance_basic_tls():
    return deepcopy(BASIC_INSTANCE_TLS)


@pytest.fixture()
def instance_all_metrics(instance_basic):
    return deepcopy(INSTANCE_ALL_METRICS)


@pytest.fixture()
def instance_stats_user(instance_basic):
    return deepcopy(INSTANCE_ALL_METRICS_STATS)


@pytest.fixture(scope='session')
def dd_environment():
    if PROXYSQL_PROTOCOL == 'pgsql':
        compose_file = os.path.join(get_here(), 'compose', 'docker-compose-pgsql.yml')
        env_vars = {
            'PGSQL_DATABASE': PGSQL_DATABASE,
            'PGSQL_USER': PGSQL_USER,
            'PGSQL_PASS': PGSQL_PASS,
        }
        conditions = [WaitFor(init_pgsql_proxy, wait=2)]
    else:
        compose_file = os.path.join(get_here(), 'compose', 'docker-compose.yml')
        env_vars = {
            'PROXY_PORT': str(PROXY_PORT),
            'MYSQL_PORT': str(MYSQL_PORT),
            'MYSQL_DATABASE': MYSQL_DATABASE,
            'MYSQL_USER': MYSQL_USER,
            'MYSQL_PASS': MYSQL_PASS,
        }
        conditions = [
            CheckDockerLogs(
                'db',
                ["MySQL init process done. Ready for start up."],
                wait=5,
            ),
            CheckDockerLogs('proxysql', ["read_only_action RO=0 phase 3"], wait=5),
            WaitFor(init_mysql, wait=2),
            WaitFor(init_proxy, wait=2),
        ]

    with TempDir('proxysql-data') as tmp_dir:
        with docker_run(
            compose_file,
            env_vars={'PROXY_ADMIN_PORT': str(PROXY_ADMIN_PORT), 'TMP_DATA_DIR': tmp_dir, **env_vars},
            conditions=conditions,
            attempts=2,
        ):
            instance = deepcopy(INSTANCE_ALL_METRICS)
            instance.update(PROTOCOL_CONFIG)
            cert_src = os.path.join(tmp_dir, 'proxysql-ca.pem')
            cert_dest = "/etc/ssl/certs/proxysql-ca.pem"
            if PROXYSQL_VERSION.startswith('2'):
                # SSL is only available with version 2.x of ProxySQL
                instance['tls_verify'] = True
                instance['tls_ca_cert'] = cert_dest
                instance['validate_hostname'] = False
            yield instance, {'docker_volumes': ['{}:{}'.format(cert_src, cert_dest)]}


def init_mysql():
    pymysql.connect(host=DOCKER_HOST, port=MYSQL_PORT, user=MYSQL_USER, password=MYSQL_PASS)


def init_proxy():
    pymysql.connect(host=DOCKER_HOST, port=PROXY_PORT, user=MYSQL_USER, password=MYSQL_PASS)


def init_pgsql_proxy():
    url = 'postgresql://{}:{}@proxysql:6133/{}'.format(PGSQL_USER, PGSQL_PASS, PGSQL_DATABASE)
    run_command(['docker', 'exec', 'db', 'psql', url, '-c', 'SELECT 1'], capture=True, check=True)


def get_check(instance):
    """Simple helper method to get a check instance from a config instance."""
    return ProxysqlCheck('proxysql', {}, [instance])


def _assert_all_metrics(aggregator, metrics=ALL_METRICS):
    for metric in metrics:
        aggregator.assert_metric(metric)
        for tag in PROTOCOL_TAGS:
            aggregator.assert_metric_has_tag(metric, tag)

    aggregator.assert_all_metrics_covered()


def _assert_metadata(datadog_agent, check_id=''):
    raw_version = PROXYSQL_VERSION
    major, minor = raw_version.split('.')[:2]
    version_metadata = {
        'version.scheme': 'semver',
        'version.major': major,
        'version.minor': minor,
        'version.patch': mock.ANY,
        'version.raw': mock.ANY,
    }
    datadog_agent.assert_metadata(check_id, version_metadata)
