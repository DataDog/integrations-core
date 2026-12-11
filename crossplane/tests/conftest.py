# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import os
from typing import Any, Iterator

import pytest

from datadog_checks.dev import run_command
from datadog_checks.dev.conditions import WaitFor
from datadog_checks.dev.kind import kind_run

from .common import (
    CORE_ENDPOINT,
    CORE_SERVICE_PROXY,
    FULL_METRICS_INSTANCE_OPTIONS,
    PROVIDER_ENDPOINT,
    PROVIDER_SERVICE_PROXY,
)

HERE = os.path.dirname(os.path.abspath(__file__))
KIND_DIR = os.path.join(HERE, 'kind')

NAMESPACE = 'crossplane-system'
# See tests/kind/README.md: the chart version flows from the Hatch matrix via CROSSPLANE_VERSION.
CROSSPLANE_VERSION = os.environ.get('CROSSPLANE_VERSION', '2.5.0')


def _kubectl(*args: str) -> None:
    run_command(['kubectl', *args], check=True)


def _apply(*manifests: str, namespace: str | None = None) -> None:
    for manifest in manifests:
        args = ['apply', '-f', os.path.join(KIND_DIR, manifest)]
        if namespace:
            args.extend(['-n', namespace])
        _kubectl(*args)


def _wait_condition(kind: str, name: str, condition: str, namespace: str | None = None, timeout: str = '300s') -> None:
    args = ['wait', kind, name, f'--for=condition={condition}', f'--timeout={timeout}']
    if namespace:
        args.extend(['-n', namespace])
    _kubectl(*args)


def _wait_pods_ready(label_selector: str, namespace: str, timeout: str = '300s') -> None:
    _kubectl('wait', 'pod', '-l', label_selector, '-n', namespace, '--for=condition=Ready', f'--timeout={timeout}')


def _wait_for_family(service_proxy_path: str, family: str) -> None:
    result = run_command(['kubectl', 'get', '--raw', service_proxy_path], capture='out', check=True)
    if family not in result.stdout:
        raise AssertionError(f'{family} is not yet served at {service_proxy_path}')


def _delete(kind: str, name: str, namespace: str | None = None) -> None:
    args = ['delete', kind, name, '--wait=true', '--timeout=300s']
    if namespace:
        args.extend(['-n', namespace])
    _kubectl(*args)


def _wait_for_families(service_proxy_path: str, *families: str) -> None:
    for family in families:
        WaitFor(_wait_for_family, attempts=120, wait=2, args=(service_proxy_path, family))()


def delete_lab_resources() -> None:
    """Delete the XR and then the XRD, so the deletion and controller-stop families get recorded."""
    # The XRD can't be deleted while XRs of its kind exist.
    _delete('xnopapp', 'app-1', namespace='default')
    _wait_for_families(PROVIDER_SERVICE_PROXY, 'crossplane_managed_resource_deletion_seconds_bucket{')

    _delete('compositeresourcedefinition.apiextensions.crossplane.io', 'xnopapps.example.crossplane.io')
    _wait_for_families(CORE_SERVICE_PROXY, 'engine_controllers_stopped_total{')


def setup_crossplane() -> None:
    run_command(
        [
            'helm',
            'upgrade',
            '--install',
            'crossplane',
            'crossplane',
            '--repo',
            'https://charts.crossplane.io/stable',
            '--version',
            CROSSPLANE_VERSION,
            '--namespace',
            NAMESPACE,
            '--create-namespace',
            '--set',
            'metrics.enabled=true',
            '--wait',
        ],
        check=True,
    )

    _apply('packages.yaml')
    _wait_condition('provider.pkg.crossplane.io', 'provider-nop', 'Healthy')
    _wait_condition('function.pkg.crossplane.io', 'function-patch-and-transform', 'Healthy')
    _wait_pods_ready('pkg.crossplane.io/provider=provider-nop', NAMESPACE)

    # The chart and the package manager create no Services for the metrics port.
    _apply('metrics-services.yaml')

    _apply('xrd.yaml')
    _wait_condition(
        'compositeresourcedefinition.apiextensions.crossplane.io',
        'xnopapps.example.crossplane.io',
        'Established',
    )

    _apply('xr.yaml')
    _wait_condition('xnopapp', 'app-1', 'Ready', namespace='default')

    # Prove, from the host, that every Service selects its workload on the metrics port and
    # actually serves the family the check is expected to scrape.
    WaitFor(_wait_for_family, attempts=120, wait=2, args=(CORE_SERVICE_PROXY, 'function_run_function_request_total'))()
    WaitFor(
        _wait_for_family, attempts=120, wait=2, args=(PROVIDER_SERVICE_PROXY, 'crossplane_managed_resource_exists')
    )()

    delete_lab_resources()


@pytest.fixture(scope='session')
def dd_environment() -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    with kind_run(conditions=[setup_crossplane]) as kubeconfig:
        instances = [
            {'openmetrics_endpoint': CORE_ENDPOINT, **FULL_METRICS_INSTANCE_OPTIONS},
            {'openmetrics_endpoint': PROVIDER_ENDPOINT, **FULL_METRICS_INSTANCE_OPTIONS},
        ]
        yield (
            {'instances': instances},
            {'agent_type': 'kubernetes', 'kubernetes': {'kubeconfig': kubeconfig}},
        )
