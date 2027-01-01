# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests

from datadog_checks.dev import docker_run
from datadog_checks.dev.conditions import WaitFor
from datadog_checks.dev.docker import get_docker_hostname

HERE = Path(__file__).parent
DOCKER_DIR = HERE / 'docker'
CA_MOUNT_PATH = '/tmp/tenable-sc/ca.pem'
E2E_PORT = 18443


@pytest.fixture
def instance() -> dict[str, Any]:
    return {
        'url': 'https://tenable-sc.example.com',
        'access_key': 'access-key',
        'secret_key': 'secret-key',
        'repositories': [],
        'plugin_types': ['active'],
        'severities': [1, 2, 3, 4],
        'lookback_days': 30,
        'overlap_days': 2,
        'finding_ttl_days': 30,
        'page_size': 2,
        'max_findings_per_run': 100,
        'include_plugin_output': False,
        'collect_mitigated': False,
        'full_resync_interval_hours': 24,
    }


@pytest.fixture
def finding() -> dict[str, Any]:
    return {
        'pluginID': '19506',
        'pluginName': 'Nessus Scan Information',
        'family': {'id': '1', 'name': 'General', 'type': 'active'},
        'severity': {'id': '3', 'name': 'High'},
        'ip': '192.0.2.10',
        'dnsName': 'host.example.com',
        'hostUUID': 'host-uuid',
        'vulnUUID': 'vuln-uuid',
        'port': '443',
        'protocol': 'TCP',
        'firstSeen': '1700000000',
        'lastSeen': '1700001000',
        'lastMitigated': '1700002000',
        'hasBeenMitigated': '0',
        'repository': {'id': '1', 'name': 'Repository 1'},
        'pluginText': 'output',
    }


@pytest.fixture(scope='session')
def e2e_instance() -> dict[str, Any]:
    host = get_docker_hostname()
    return {
        'url': f'https://{host}:{E2E_PORT}',
        'access_key': 'access-key',
        'secret_key': 'secret-key',
        'repositories': [1, 2, 3],
        'plugin_types': ['active', 'passive', 'compliance'],
        'page_size': 1000,
        'max_findings_per_run': 10000,
        'tls_ca_cert': CA_MOUNT_PATH,
    }


@pytest.fixture(scope='session')
def dd_environment(e2e_instance: dict[str, Any]):
    url = e2e_instance['url']

    def server_is_ready():
        response = requests.get(
            f'{url}/rest/system',
            headers={'x-apikey': 'accesskey=access-key; secretkey=secret-key;'},
            verify=DOCKER_DIR / 'ca.pem',
            timeout=2,
        )
        response.raise_for_status()

    with docker_run(
        str(DOCKER_DIR / 'docker-compose.yaml'),
        env_vars={'PORT': str(E2E_PORT)},
        conditions=[WaitFor(server_is_ready)],
        build=True,
    ):
        metadata = {'docker_volumes': [f'{DOCKER_DIR / "ca.pem"}:{CA_MOUNT_PATH}']}
        yield e2e_instance, metadata
