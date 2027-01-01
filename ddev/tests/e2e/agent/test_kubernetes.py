# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import subprocess
from unittest.mock import MagicMock

import pytest

from ddev.e2e.agent.constants import AgentEnvVars
from ddev.e2e.agent.kubernetes import KubernetesAgent
from ddev.integration.core import Integration
from ddev.repo.config import RepositoryConfig

TEST_KUBECONFIG = '/tmp/kubeconfig'
TEST_NAMESPACE = 'ddev-agent'
TEST_STATEFULSET = 'ddev-agent'
TEST_POD = 'ddev-agent-0'
TEST_CONTAINER = 'agent'
TEST_PREPARED_MARKER = '/home/.ddev-agent-prepared'


@pytest.fixture(scope='module')
def get_integration(local_repo):
    def _get_integration(name):
        return Integration(local_repo / name, local_repo, RepositoryConfig(local_repo / '.ddev' / 'config.toml'))

    return _get_integration


@pytest.fixture
def config_file(temp_dir):
    path = temp_dir / 'config' / 'velero.yaml'
    path.parent.ensure_dir_exists()
    path.write_text('instances: []\n')
    return path


@pytest.fixture
def auto_conf(temp_dir):
    path = temp_dir / 'auto_conf.yaml'
    path.write_text('ad_identifiers:\n  - velero\n')
    return path


@pytest.fixture
def metadata(auto_conf):
    return {
        'kubernetes': {
            'kubeconfig': TEST_KUBECONFIG,
            'auto_conf': str(auto_conf),
        },
    }


@pytest.fixture
def agent(app, get_integration, metadata, config_file):
    return KubernetesAgent(app, get_integration('velero'), 'py3.12', metadata, config_file)


def successful_process(command, *, stdout=b'', stderr=None):
    return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=stderr)


@pytest.fixture
def run_command(app, mocker):
    def run(command, **kwargs):
        if command[-2:] == ['config', 'current-context']:
            return successful_process(command, stdout=b'kind-test\n')
        if command[-4:] == ['get', 'nodes', '-o', 'json']:
            nodes = {'items': [{'metadata': {'name': 'kind-control-plane'}, 'spec': {}}]}
            return successful_process(command, stdout=json.dumps(nodes).encode())
        return successful_process(command)

    return mocker.patch.object(app.platform, 'run_command', side_effect=run)


def command_calls(run_command):
    return [call.args[0] for call in run_command.call_args_list]


def option_value(command: list[str], option: str) -> str:
    return command[command.index(option) + 1]


def find_kubectl_command(calls: list[list[str]], expected: list[str]) -> int:
    matches = []
    for index, command in enumerate(calls):
        kubectl_args = command[: command.index('--')] if '--' in command else command
        contains_expected = any(
            kubectl_args[start : start + len(expected)] == expected
            for start in range(len(kubectl_args) - len(expected) + 1)
        )
        if not contains_expected:
            continue

        assert command[0] == 'kubectl'
        assert option_value(kubectl_args, '--kubeconfig') == TEST_KUBECONFIG
        matches.append(index)

    assert len(matches) == 1, f'Expected one kubectl command containing {expected!r}, found {len(matches)}'
    return matches[0]


def exec_command_indices(calls: list[list[str]], expected: list[str]) -> list[int]:
    return [
        index
        for index, command in enumerate(calls)
        if '--' in command and command[command.index('--') + 1 :] == expected
    ]


def find_exec_command(calls: list[list[str]], expected: list[str]) -> int:
    matches = []
    for index, command in enumerate(calls):
        if 'exec' not in command or '--' not in command:
            continue

        separator = command.index('--')
        payload = command[separator + 1 :]
        if payload != expected:
            continue

        kubectl_args = command[:separator]
        assert command[0] == 'kubectl'
        assert option_value(kubectl_args, '--kubeconfig') == TEST_KUBECONFIG
        assert option_value(kubectl_args, '--namespace') == TEST_NAMESPACE
        assert f'pod/{TEST_POD}' in kubectl_args
        assert option_value(kubectl_args, '--container') == TEST_CONTAINER
        matches.append(index)

    assert len(matches) == 1, f'Expected one kubectl exec payload matching {expected!r}, found {len(matches)}'
    return matches[0]


def find_copy_command(calls: list[list[str]], source: str, destination: str) -> int:
    matches = []
    for index, command in enumerate(calls):
        if 'cp' not in command or source not in command or destination not in command:
            continue

        assert command[0] == 'kubectl'
        assert option_value(command, '--kubeconfig') == TEST_KUBECONFIG
        assert option_value(command, '--container') == TEST_CONTAINER
        assert command.index(source) < command.index(destination)
        matches.append(index)

    assert len(matches) == 1, f'Expected one kubectl cp from {source!r} to {destination!r}, found {len(matches)}'
    return matches[0]


def test_start_uses_selected_image_rbac_config_and_local_packages(
    agent, metadata, config_file, auto_conf, temp_dir, run_command
):
    local_base = temp_dir / 'datadog_checks_base'
    local_base.ensure_dir_exists()
    integration = temp_dir / 'velero'
    integration.ensure_dir_exists()
    metadata['start_commands'] = ['echo start']
    metadata['post_install_commands'] = ['echo post-install']

    agent.start(
        agent_build='registry.example.com/datadog-agent:test',
        local_packages={local_base: '[kube]', integration: '[deps]'},
        env_vars={'DD_SITE': 'datadoghq.com'},
    )

    calls = command_calls(run_command)
    prefix = ['kubectl', '--kubeconfig', TEST_KUBECONFIG]
    context_index = find_kubectl_command(calls, ['config', 'current-context'])
    topology_index = find_kubectl_command(calls, ['get', 'nodes', '-o', 'json'])
    create_calls = [call for call in run_command.call_args_list if call.args[0] == [*prefix, 'create', '-f', '-']]
    assert len(create_calls) == 1
    create_index = run_command.call_args_list.index(create_calls[0])
    assert context_index < topology_index < create_index
    manifest = json.loads(create_calls[0].kwargs['input'])
    resources = {item['kind']: item for item in manifest['items']}
    assert resources['Namespace']['metadata']['name'] == 'ddev-agent'
    assert resources['ServiceAccount']['metadata']['namespace'] == 'ddev-agent'
    assert resources['ClusterRole']['metadata']['name'] == 'ddev-agent'
    assert resources['ClusterRoleBinding']['metadata']['name'] == 'ddev-agent'
    assert resources['ClusterRoleBinding']['roleRef']['name'] == 'ddev-agent'
    assert resources['ClusterRoleBinding']['subjects'][0]['namespace'] == 'ddev-agent'
    stateful_set = resources['StatefulSet']
    assert stateful_set['metadata']['namespace'] == 'ddev-agent'
    assert stateful_set['metadata']['name'] == TEST_STATEFULSET
    assert stateful_set['spec']['replicas'] == 1
    pod = stateful_set['spec']['template']
    assert pod['spec']['containers'][0]['name'] == 'agent'
    assert pod['spec']['containers'][0]['image'] == 'registry.example.com/datadog-agent:test'
    assert pod['spec']['containers'][0]['imagePullPolicy'] == 'Always'
    assert pod['spec']['serviceAccountName'] == 'ddev-agent'
    resource_labels = {'app.kubernetes.io/managed-by': 'ddev'}
    for kind in ('Namespace', 'ServiceAccount', 'ClusterRole', 'ClusterRoleBinding', 'StatefulSet'):
        assert resources[kind]['metadata']['labels'] == resource_labels
    assert pod['metadata']['labels'] == {**resource_labels, 'app.kubernetes.io/name': 'ddev-agent'}
    assert stateful_set['spec']['selector']['matchLabels'] == pod['metadata']['labels']
    assert resources['ClusterRole']['rules'] == [
        {'apiGroups': [''], 'resources': ['nodes'], 'verbs': ['get', 'list', 'watch']},
        {
            'apiGroups': [''],
            'resources': ['nodes/metrics', 'nodes/spec', 'nodes/stats', 'nodes/proxy'],
            'verbs': ['get'],
        },
        {
            'apiGroups': [''],
            'resources': ['pods', 'endpoints', 'services'],
            'verbs': ['get', 'list', 'watch'],
        },
    ]
    env = {item['name']: item.get('value') for item in pod['spec']['containers'][0]['env']}
    assert env['DD_API_KEY'] == 'a' * 32
    assert env['DD_SITE'] == 'datadoghq.com'
    assert env['DD_AGENT_TELEMETRY_ENABLED'] == 'false'
    assert env['DD_AUTOCONFIG_FROM_ENVIRONMENT'] == 'true'
    assert 'DD_KUBERNETES_KUBELET_HOST' in env
    assert 'DD_KUBERNETES_KUBELET_NODENAME' in env

    start_index = find_exec_command(calls, ['echo', 'start'])
    post_install_index = find_exec_command(calls, ['echo', 'post-install'])
    local_base_copy_index = find_copy_command(
        calls,
        local_base.name,
        f'{TEST_NAMESPACE}/{TEST_POD}:/home/datadog_checks_base',
    )
    install_index = find_exec_command(
        calls,
        [
            '/opt/datadog-agent/embedded/bin/python3',
            '-m',
            'pip',
            'install',
            '--disable-pip-version-check',
            '-e',
            '/home/datadog_checks_base[kube]',
        ],
    )
    config_copy_index = find_copy_command(
        calls,
        config_file.name,
        f'{TEST_NAMESPACE}/{TEST_POD}:/etc/datadog-agent/conf.d/velero.d/conf.yaml',
    )
    auto_conf_copy_index = find_copy_command(
        calls,
        auto_conf.name,
        f'{TEST_NAMESPACE}/{TEST_POD}:/etc/datadog-agent/conf.d/velero.d/auto_conf.yaml',
    )
    marker_index = find_exec_command(calls, ['touch', TEST_PREPARED_MARKER])
    agent_ready_index = find_exec_command(calls, ['agent', 'status'])
    prepared_indices = exec_command_indices(calls, ['test', '-f', TEST_PREPARED_MARKER])
    assert len(prepared_indices) == 1
    assert start_index < post_install_index < marker_index < agent_ready_index < prepared_indices[0]
    assert max(install_index, config_copy_index, auto_conf_copy_index) < marker_index
    assert metadata['kubernetes']['local_packages'] == {
        str(local_base): '[kube]',
        str(integration): '[deps]',
    }
    local_base_copy = run_command.call_args_list[local_base_copy_index]
    assert local_base_copy.kwargs['check'] is True
    assert local_base_copy.kwargs['cwd'] == local_base.resolve().parent


@pytest.mark.parametrize('wait_timeout', [0, True])
def test_rejects_invalid_wait_timeout_before_creating_resources(agent, metadata, run_command, wait_timeout):
    metadata['kubernetes']['wait_timeout'] = wait_timeout

    with pytest.raises(ValueError, match='wait_timeout'):
        agent.start(agent_build='', local_packages={}, env_vars={})

    run_command.assert_not_called()


@pytest.mark.parametrize(
    ('env_vars', 'expected'),
    [
        ({AgentEnvVars.DOGSTATSD_PORT: '8125'}, 'DogStatsD exposure'),
        ({AgentEnvVars.LOGS_ENABLED: 'true'}, 'shared-file log collection'),
    ],
)
def test_rejects_unsupported_options_before_creating_resources(agent, run_command, env_vars, expected):
    with pytest.raises(NotImplementedError, match=expected):
        agent.start(agent_build='', local_packages={}, env_vars=env_vars)

    run_command.assert_not_called()


def agent_container_command(run_command: MagicMock) -> list[str]:
    create_call = next(call for call in run_command.call_args_list if call.args[0][-3:] == ['create', '-f', '-'])
    items = json.loads(create_call.kwargs['input'])['items']
    stateful_set = next(item for item in items if item['kind'] == 'StatefulSet')
    return stateful_set['spec']['template']['spec']['containers'][0]['command']


@pytest.mark.requires_unix
def test_container_command_given_unprepared_container_waits_before_image_entrypoint(agent, run_command, temp_dir):
    agent.start(agent_build='', local_packages={}, env_vars={})
    shell, option, script = agent_container_command(run_command)
    marker = temp_dir / 'prepared'
    entrypoint = temp_dir / 'entrypoint.sh'
    entrypoint.write_text('#!/bin/sh\necho started\n')
    entrypoint.chmod(0o755)
    # The real paths only exist in the Agent image, so run the same script against temporary ones.
    script = script.replace(TEST_PREPARED_MARKER, str(marker)).replace('/bin/entrypoint.sh', str(entrypoint))

    process = subprocess.Popen([shell, option, script], stdout=subprocess.PIPE)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            process.wait(timeout=0.5)
        marker.touch()
        stdout, _ = process.communicate(timeout=10)
    finally:
        process.kill()

    assert stdout == b'started\n'


@pytest.mark.parametrize(
    ('previous_logs_returncode', 'expected_requests'),
    [
        pytest.param(0, ['previous'], id='container_replaced'),
        # The exited container is still the current one, so it has no previous logs yet.
        pytest.param(1, ['previous', 'current'], id='container_not_replaced_yet'),
    ],
)
def test_start_given_agent_exit_during_startup_reports_exited_container_logs(
    agent, run_command, previous_logs_returncode, expected_requests
):
    respond = run_command.side_effect

    def run(command, **kwargs):
        # The Agent exited, so there is neither a running Agent nor a marker.
        if command[-2:] == ['agent', 'status'] or command[-3:] == ['test', '-f', TEST_PREPARED_MARKER]:
            return subprocess.CompletedProcess(command, 1)
        if '--previous' in command:
            return subprocess.CompletedProcess(command, previous_logs_returncode)
        return respond(command, **kwargs)

    run_command.side_effect = run

    with pytest.raises(RuntimeError, match='may have restarted'):
        agent.start(agent_build='', local_packages={}, env_vars={})

    log_requests = [
        'previous' if '--previous' in command else 'current'
        for command in command_calls(run_command)
        if 'logs' in command
    ]
    assert log_requests == expected_requests


def test_start_given_image_config_discards_it_before_agent_starts(agent, run_command):
    agent.start(agent_build='', local_packages={}, env_vars={})

    calls = command_calls(run_command)
    # The image's startup copies `/conf.d` over the configuration that ddev installed.
    discard_index = find_exec_command(
        calls, ['rm', '-f', '/conf.d/velero.d/conf.yaml', '/conf.d/velero.d/auto_conf.yaml']
    )
    assert discard_index < find_exec_command(calls, ['touch', TEST_PREPARED_MARKER])


def test_start_given_no_fixture_auto_conf_keeps_image_auto_conf(agent, metadata, run_command):
    del metadata['kubernetes']['auto_conf']

    agent.start(agent_build='', local_packages={}, env_vars={})

    find_exec_command(command_calls(run_command), ['rm', '-f', '/conf.d/velero.d/conf.yaml'])


def test_rejects_non_kind_context_before_inspecting_cluster(agent, app, mocker):
    run_command = mocker.patch.object(
        app.platform,
        'run_command',
        return_value=successful_process([], stdout=b'prod\n'),
    )

    with pytest.raises(RuntimeError, match='non-Kind Kubernetes context `prod`'):
        agent.start(agent_build='', local_packages={}, env_vars={})

    run_command.assert_called_once_with(
        ['kubectl', '--kubeconfig', TEST_KUBECONFIG, 'config', 'current-context'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def test_rejects_multi_node_clusters(agent, app, mocker):
    nodes = {'items': [{'metadata': {'name': 'one'}, 'spec': {}}, {'metadata': {'name': 'two'}, 'spec': {}}]}

    def run(command, **kwargs):
        if command[-2:] == ['config', 'current-context']:
            return successful_process(command, stdout=b'kind-test\n')
        return successful_process(command, stdout=json.dumps(nodes).encode())

    run_command = mocker.patch.object(app.platform, 'run_command', side_effect=run)

    with pytest.raises(NotImplementedError, match='exactly one schedulable node'):
        agent.start(agent_build='', local_packages={}, env_vars={})

    calls = command_calls(run_command)
    context_index = find_kubectl_command(calls, ['config', 'current-context'])
    topology_index = find_kubectl_command(calls, ['get', 'nodes', '-o', 'json'])
    assert context_index < topology_index
    assert not any('create' in command for command in calls)
    for index in (context_index, topology_index):
        assert run_command.call_args_list[index].kwargs['stdout'] is subprocess.PIPE
        assert run_command.call_args_list[index].kwargs['stderr'] is subprocess.PIPE


def test_validation_ignores_kubectl_warnings(agent, app, mocker):
    warning = b'Warning: deprecated API\n'
    nodes = {'items': [{'metadata': {'name': 'kind-control-plane'}, 'spec': {}}]}
    run_command = mocker.patch.object(
        app.platform,
        'run_command',
        side_effect=[
            successful_process([], stdout=b'kind-test\n', stderr=warning),
            successful_process([], stdout=json.dumps(nodes).encode(), stderr=warning),
        ],
    )

    agent._validate_context()
    agent._validate_topology()

    assert all(call.kwargs['stderr'] is subprocess.PIPE for call in run_command.call_args_list)


def test_partial_manifest_creation_failure_is_propagated(agent, app, mocker):
    nodes = {'items': [{'metadata': {'name': 'kind-control-plane'}, 'spec': {}}]}

    def run(command, **kwargs):
        if command[-2:] == ['config', 'current-context']:
            return successful_process(command, stdout=b'kind-test\n')
        if command[-4:] == ['get', 'nodes', '-o', 'json']:
            return successful_process(command, stdout=json.dumps(nodes).encode())
        if command[-3:] == ['create', '-f', '-']:
            return subprocess.CompletedProcess(command, 1, stdout=b'', stderr=b'namespace already exists')
        return successful_process(command)

    run_command = mocker.patch.object(app.platform, 'run_command', side_effect=run)

    with pytest.raises(RuntimeError, match='Unable to create Kubernetes Agent resources'):
        agent.start(agent_build='', local_packages={}, env_vars={})

    calls = command_calls(run_command)
    assert sum(command[-3:] == ['create', '-f', '-'] for command in calls) == 1
    assert not any('apply' in command or 'wait' in command for command in calls)


def test_invoke_synchronizes_config_and_environment(agent, config_file, auto_conf, run_command):
    config_file.write_text('instances:\n  - openmetrics_endpoint: http://velero:8085/metrics\n')

    agent.invoke(['check', 'velero', '--json'], env_vars={'ZED': 'last', 'ALPHA': 'first'})

    calls = command_calls(run_command)
    config_copy_index = find_copy_command(
        calls,
        config_file.name,
        f'{TEST_NAMESPACE}/{TEST_POD}:/etc/datadog-agent/conf.d/velero.d/conf.yaml',
    )
    auto_conf_copy_index = find_copy_command(
        calls,
        auto_conf.name,
        f'{TEST_NAMESPACE}/{TEST_POD}:/etc/datadog-agent/conf.d/velero.d/auto_conf.yaml',
    )
    invoke_index = find_exec_command(
        calls,
        ['env', 'ALPHA=first', 'ZED=last', 'agent', 'check', 'velero', '--json'],
    )
    prepared_indices = exec_command_indices(calls, ['test', '-f', TEST_PREPARED_MARKER])
    assert run_command.call_args_list[invoke_index].kwargs['check'] is True
    assert len(prepared_indices) == 2
    assert prepared_indices[0] < config_copy_index < auto_conf_copy_index < invoke_index < prepared_indices[1]


def test_invoke_removes_pod_config_when_host_config_is_absent(agent, config_file, run_command):
    config_file.remove()

    agent.invoke(['status'])

    calls = command_calls(run_command)
    find_exec_command(calls, ['rm', '-f', '/etc/datadog-agent/conf.d/velero.d/conf.yaml'])


def test_stop_is_no_op(agent, run_command):
    agent.stop()

    run_command.assert_not_called()


def test_restart_given_running_environment_prepares_replacement_pod(
    agent, metadata, config_file, temp_dir, run_command
):
    local_package = temp_dir / 'velero-source'
    local_package.ensure_dir_exists()
    metadata['kubernetes']['local_packages'] = {str(local_package): '[deps]'}

    agent.restart()

    calls = command_calls(run_command)
    restart_index = find_kubectl_command(calls, ['rollout', 'restart'])
    assert f'statefulset/{TEST_STATEFULSET}' in calls[restart_index]
    rollout_index = find_kubectl_command(calls, ['rollout', 'status'])
    install_index = find_exec_command(
        calls,
        [
            '/opt/datadog-agent/embedded/bin/python3',
            '-m',
            'pip',
            'install',
            '--disable-pip-version-check',
            '-e',
            '/home/velero-source[deps]',
        ],
    )
    config_copy_index = find_copy_command(
        calls,
        config_file.name,
        f'{TEST_NAMESPACE}/{TEST_POD}:/etc/datadog-agent/conf.d/velero.d/conf.yaml',
    )
    marker_index = find_exec_command(calls, ['touch', TEST_PREPARED_MARKER])
    agent_ready_index = find_exec_command(calls, ['agent', 'status'])
    assert restart_index < rollout_index < install_index < config_copy_index < marker_index < agent_ready_index


def test_restart_rejects_unsafe_local_package_destination(agent, metadata, run_command):
    metadata['kubernetes']['local_packages'] = {'..': '[deps]'}

    with pytest.raises(ValueError, match='local package path'):
        agent.restart()

    run_command.assert_not_called()


def test_enter_shell_starts_interactive_bash(agent, run_command):
    agent.enter_shell()

    calls = command_calls(run_command)
    shell_index = find_exec_command(calls, ['bash'])
    kubectl_args = calls[shell_index][: calls[shell_index].index('--')]
    assert '-it' in kubectl_args
    assert run_command.call_args_list[shell_index].kwargs['check'] is True


def test_show_logs_targets_agent_container(agent, run_command):
    agent.show_logs()

    calls = command_calls(run_command)
    logs_index = find_kubectl_command(calls, ['logs'])
    command = calls[logs_index]
    assert option_value(command, '--namespace') == TEST_NAMESPACE
    assert f'pod/{TEST_POD}' in command
    assert option_value(command, '--container') == TEST_CONTAINER
    assert run_command.call_args_list[logs_index].kwargs['check'] is True


def test_kubeconfig_validation(app, get_integration, config_file):
    agent = KubernetesAgent(app, get_integration('velero'), 'py3.12', {'kubernetes': {}}, config_file)
    with pytest.raises(ValueError, match='non-empty `kubeconfig`'):
        _ = agent._kubeconfig


@pytest.mark.parametrize('kubernetes_metadata', [None, 'kubeconfig'], ids=['missing', 'not_a_mapping'])
def test_rejects_metadata_without_kubernetes_mapping(app, get_integration, config_file, kubernetes_metadata):
    metadata = {} if kubernetes_metadata is None else {'kubernetes': kubernetes_metadata}
    agent = KubernetesAgent(app, get_integration('velero'), 'py3.12', metadata, config_file)

    with pytest.raises(ValueError, match='requires a `kubernetes` metadata mapping'):
        _ = agent._kubeconfig
