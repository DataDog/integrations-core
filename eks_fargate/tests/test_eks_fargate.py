# (C) Datadog, Inc. 2020
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os

from datadog_checks.dev import EnvVars
from datadog_checks.eks_fargate import EksFargateCheck
from datadog_checks.eks_fargate.eks_fargate import KUBELET_NODE_ENV_VAR, extract_resource_values

HERE = os.path.abspath(os.path.dirname(__file__))


def mock_from_file(fname):
    with open(os.path.join(HERE, 'fixtures', fname)) as f:
        return f.read()


def test_eksfargate(dd_run_check, aggregator, fake_http_response):
    # The root conftest stubs kubeutil with this kubelet URL. The pod list is served over HTTP so the run covers
    # the kubelet query, whose errors retrieve_pod_list would otherwise swallow.
    fake_http_response('http://127.0.0.1:10255/pods', mock_from_file('pods.json'))
    with EnvVars(
        {
            KUBELET_NODE_ENV_VAR: 'fargate-foo',
        }
    ):
        instance = {'tags': ['foo:bar']}
        check = EksFargateCheck('eks_fargate', {}, [instance])
        dd_run_check(check)
        aggregator.assert_metric(
            check.NAMESPACE + '.pods.running',
            value=1,
            tags=['virtual_node:fargate-foo', 'foo:bar'],
        )
        aggregator.assert_metric(
            check.NAMESPACE + '.cpu.capacity', value=0.25, tags=['virtual_node:fargate-foo', 'foo:bar']
        )
        aggregator.assert_metric(
            check.NAMESPACE + '.memory.capacity',
            value=536870912.0,
            tags=['virtual_node:fargate-foo', 'foo:bar'],
        )


def test_not_eksfargate(dd_run_check, aggregator, fake_http_response):
    # The kubelet serves pods, so no metrics means the check skipped them because the node isn't a Fargate one.
    fake_http_response('http://127.0.0.1:10255/pods', mock_from_file('pods.json'))
    with EnvVars(
        {
            KUBELET_NODE_ENV_VAR: 'foo',
        }
    ):
        instance = {}
        check = EksFargateCheck('eks_fargate', {}, [instance])
        dd_run_check(check)
        assert check.NAMESPACE + '.pods.running' not in aggregator._metrics
        assert check.NAMESPACE + '.cpu.capacity' not in aggregator._metrics
        assert check.NAMESPACE + '.memory.capacity' not in aggregator._metrics


def test_extract_resource_values():
    test_input = '0.25vCPU 0.5GB'
    cpu, mem = extract_resource_values(test_input)
    assert cpu == 0.25
    assert mem == 536870912.0

    test_input = '0.25vCPUa 0.5GB'
    cpu, mem = extract_resource_values(test_input)
    assert cpu == 0
    assert mem == 536870912.0

    test_input = '0.25vCPU 0.5GBa'
    cpu, mem = extract_resource_values(test_input)
    assert cpu == 0.25
    assert mem == 0
