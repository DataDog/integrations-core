# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
import shlex
import socket
import subprocess
from contextlib import ExitStack

import pytest
import stamina

from ddev.e2e.agent.docker import (
    APT_MIRROR,
    APT_PORTS_MIRROR,
    APT_RETRY_ATTEMPTS,
    APT_TRANSIENT_EXIT_CODE,
    CMD_PORT_RANGE,
    DockerAgent,
    _apt_command_kind,
    _apt_mirror_reset_script,
    _find_free_cmd_port,
)
from ddev.integration.core import Integration
from ddev.repo.config import RepositoryConfig
from ddev.utils.fs import Path


@pytest.fixture(scope='module')
def get_integration(local_repo):
    def _get_integration(name):
        return Integration(local_repo / name, local_repo, RepositoryConfig(local_repo / '.ddev' / 'config.toml'))

    return _get_integration


@pytest.fixture(autouse=True)
def free_port(mocker):
    port = 9000
    mocker.patch('ddev.e2e.agent.docker._find_free_cmd_port', return_value=port)
    return port


def apt_mirror_reset_call(mocker, docker_path, container_name):
    """The apt mirror reset that precedes start and post-install commands on Linux containers."""
    return mocker.call(
        [
            docker_path,
            'exec',
            container_name,
            'sh',
            '-c',
            _apt_mirror_reset_script(),
        ],
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


class TestStart:
    @pytest.mark.parametrize(
        'agent_build, agent_image, use_jmx',
        [
            pytest.param('', 'registry.datadoghq.com/agent-dev:master-py3', False, id='default'),
            pytest.param('registry.datadoghq.com/agent:7', 'registry.datadoghq.com/agent:7', False, id='release'),
            pytest.param(
                'registry.datadoghq.com/agent-dev:master-py3',
                'registry.datadoghq.com/agent-dev:master-py3',
                False,
                id='exact',
            ),
            pytest.param(
                'registry.datadoghq.com/agent-dev:master',
                'registry.datadoghq.com/agent-dev:master-py3-jmx',
                True,
                id='jmx',
            ),
            pytest.param(
                'registry.datadoghq.com/agent-dev:master-py3-jmx',
                'registry.datadoghq.com/agent-dev:master-py3-jmx',
                True,
                id='jmx exact',
            ),
            pytest.param(
                'my-custom-build-that-I-have-locally', 'my-custom-build-that-I-have-locally', False, id='custom build'
            ),
            pytest.param(
                'my-custom-build-that-I-have-locally',
                'my-custom-build-that-I-have-locally',
                True,
                id='custom build with jmx',
            ),
            pytest.param(
                'registry.datadoghq.com/agent:7.46.0',
                'registry.datadoghq.com/agent:7.46.0',
                False,
                id='Specific stable release',
            ),
            pytest.param(
                'registry.datadoghq.com/agent:7.45.0',
                'registry.datadoghq.com/agent:7.45.0-jmx',
                True,
                id='Specific stable release with jmx',
            ),
            pytest.param(
                'registry.datadoghq.com/agent:6.44.0-jmx',
                'registry.datadoghq.com/agent:6.44.0-jmx',
                True,
                id='Specific stable release with jmx exact',
            ),
            pytest.param(
                'registry.datadoghq.com/agent:latest',
                'registry.datadoghq.com/agent:latest',
                False,
                id='Latest stable release',
            ),
            pytest.param(
                'registry.datadoghq.com/agent-dev:master-jmx-win-servercore',
                'registry.datadoghq.com/agent-dev:master-py3-jmx-win-servercore',
                False,
                id='Servercore without version',
            ),
        ],
    )
    def test_agent_build(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
        agent_build,
        agent_image,
        use_jmx,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'use_jmx': use_jmx}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build=agent_build, local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', agent_image], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    agent_image,
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_env_vars(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(
            agent_build='',
            local_packages={},
            env_vars={
                'DD_AGENT_TELEMETRY_ENABLED': 'true',
                'DD_API_KEY': 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
                'DD_LOGS_ENABLED': 'true',
            },
        )

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=true',
                    '-e',
                    'DD_API_KEY=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_LOGS_ENABLED=true',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_docker_network(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))
        find_free_cmd_port = mocker.patch('ddev.e2e.agent.docker._find_free_cmd_port')

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'cilium'
        environment = 'py3.13-1.11'
        metadata = {'docker_network': 'kind'}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        find_free_cmd_port.assert_not_called()
        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'kind',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_docker_network_host(
        self,
        app,
        temp_dir,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        metadata = {'docker_network': 'host'}
        agent = DockerAgent(app, get_integration('postgres'), 'py3.12', metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        command = run.call_args_list[1].args[0]
        assert command[command.index('--network') + 1] == 'host'
        assert f'DD_CMD_PORT={free_port}' in command

    def test_docker_network_rejects_shared_container_namespace(
        self,
        app,
        temp_dir,
        get_integration,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        metadata = {'docker_network': 'container:another-agent'}
        agent = DockerAgent(app, get_integration('postgres'), 'py3.12', metadata, config_file)

        with pytest.raises(ValueError, match='share another container network namespace'):
            agent.start(agent_build='', local_packages={}, env_vars={})

        run.assert_not_called()

    def test_docker_network_rejects_windows_agent(
        self,
        app,
        temp_dir,
        get_integration,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        metadata = {'docker_network': 'kind', 'docker_platform': 'windows'}
        agent = DockerAgent(app, get_integration('cilium'), 'py3.13-1.11', metadata, config_file)

        with pytest.raises(ValueError, match='Custom Docker networks are not supported for Windows Agent containers'):
            agent.start(agent_build='', local_packages={}, env_vars={})

        run.assert_not_called()

    def test_no_config_file(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, temp_dir / 'config.yaml')
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_windows_container(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'docker_platform': 'windows'}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '-v',
                    f'{config_file.parent}:C:\\ProgramData\\Datadog\\conf.d\\{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    @pytest.mark.requires_linux
    def test_docker_volumes_linux(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'docker_volumes': ['/a/b/c:/d/e/f']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-v',
                    '/a/b/c:/d/e/f',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    @pytest.mark.requires_windows
    def test_docker_volumes_windows_running_linux(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'docker_volumes': ['/a/b/c:/d/e/f', f'{config_file}:/mnt/{config_file.name}']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-v',
                    '/a/b/c:/d/e/f',
                    '-v',
                    f'/{str(config_file).replace(":", "", 1).replace(os.sep, "/")}:/mnt/{config_file.name}',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    @pytest.mark.requires_windows
    def test_docker_volumes_windows_running_windows(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'docker_volumes': [f'{config_file.parent.parent}:C:\\mnt'], 'docker_platform': 'windows'}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '-v',
                    f'{config_file.parent}:C:\\ProgramData\\Datadog\\conf.d\\{integration}.d',
                    '-v',
                    f'{config_file.parent.parent}:C:\\mnt',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_retry_pull_image(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch(
            'subprocess.run',
            side_effect=[
                mocker.MagicMock(returncode=1),
                mocker.MagicMock(returncode=1),
                mocker.MagicMock(returncode=0),
                mocker.MagicMock(returncode=0),
            ],
        )

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, temp_dir / 'config.yaml')
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_custom_hosts(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'custom_hosts': [['host2', '127.0.0.1'], ['host1', '127.0.0.1']]}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    '--add-host',
                    'host2:127.0.0.1',
                    '--add-host',
                    'host1:127.0.0.1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_dogstatsd_port(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={'DD_DOGSTATSD_PORT': '9000'})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_DOGSTATSD_PORT=9000',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    '-p',
                    '9000:9000/udp',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_proxies(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'proxy': {'http': 'http://localhost:8080', 'https': 'https://localhost:4443'}}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_PROXY_HTTP=http://localhost:8080',
                    '-e',
                    'DD_PROXY_HTTPS=https://localhost:4443',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_start_commands(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'start_commands': ['echo "hello world"']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
            apt_mirror_reset_call(mocker, docker_path, f'dd_{integration}_{environment}'),
            mocker.call([docker_path, 'exec', f'dd_{integration}_{environment}', 'echo', 'hello world'], shell=False),
            mocker.call(
                [docker_path, 'restart', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_post_install_commands(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'post_install_commands': ['echo "hello world"']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
            apt_mirror_reset_call(mocker, docker_path, f'dd_{integration}_{environment}'),
            mocker.call([docker_path, 'exec', f'dd_{integration}_{environment}', 'echo', 'hello world'], shell=False),
            mocker.call(
                [docker_path, 'restart', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_local_packages_linux_container(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={temp_dir / 'foo': '[deps]'}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-v',
                    f'{temp_dir / "foo"}:/home/foo',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
            mocker.call(
                [
                    docker_path,
                    'exec',
                    f'dd_{integration}_{environment}',
                    '/opt/datadog-agent/embedded/bin/python3',
                    '-m',
                    'pip',
                    'install',
                    '--disable-pip-version-check',
                    '-e',
                    '/home/foo[deps]',
                ],
                shell=False,
            ),
            mocker.call(
                [docker_path, 'restart', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_local_packages_windows_container(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'docker_platform': 'windows'}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={temp_dir / 'foo': '[deps]'}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '-v',
                    f'{config_file.parent}:C:\\ProgramData\\Datadog\\conf.d\\{integration}.d',
                    '-v',
                    f'{temp_dir / "foo"}:C:\\Users\\ContainerAdministrator\\foo',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
            mocker.call(
                [
                    docker_path,
                    'exec',
                    f'dd_{integration}_{environment}',
                    'C:\\Program Files\\Datadog\\Datadog Agent\\embedded3\\python.exe',
                    '-m',
                    'pip',
                    'install',
                    '--disable-pip-version-check',
                    '-e',
                    'C:\\Users\\ContainerAdministrator\\foo[deps]',
                ],
                shell=False,
            ),
            mocker.call(
                [docker_path, 'restart', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_all_post_run_logic(
        self,
        app,
        temp_dir,
        default_hostname,
        get_integration,
        docker_path,
        free_port,
        mocker,
    ):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'start_commands': ['echo "hello world1"'], 'post_install_commands': ['echo "hello world2"']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={temp_dir / 'foo': '[deps]'}, env_vars={})

        assert run.call_args_list == [
            mocker.call([docker_path, 'pull', 'registry.datadoghq.com/agent-dev:master-py3'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'run',
                    '-d',
                    '--name',
                    f'dd_{integration}_{environment}',
                    '--network',
                    'host',
                    '-v',
                    '/proc:/host/proc',
                    '-v',
                    f'{config_file.parent}:/etc/datadog-agent/conf.d/{integration}.d',
                    '-v',
                    f'{temp_dir / "foo"}:/home/foo',
                    '-e',
                    'DD_AGENT_TELEMETRY_ENABLED=false',
                    '-e',
                    'DD_API_KEY=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    '-e',
                    'DD_APM_ENABLED=false',
                    '-e',
                    f'DD_CMD_PORT={free_port}',
                    '-e',
                    'DD_EXPVAR_PORT=5000',
                    '-e',
                    f'DD_HOSTNAME={default_hostname}',
                    '-e',
                    'DD_TELEMETRY_ENABLED=1',
                    'registry.datadoghq.com/agent-dev:master-py3',
                ],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
            apt_mirror_reset_call(mocker, docker_path, f'dd_{integration}_{environment}'),
            mocker.call([docker_path, 'exec', f'dd_{integration}_{environment}', 'echo', 'hello world1'], shell=False),
            mocker.call(
                [
                    docker_path,
                    'exec',
                    f'dd_{integration}_{environment}',
                    '/opt/datadog-agent/embedded/bin/python3',
                    '-m',
                    'pip',
                    'install',
                    '--disable-pip-version-check',
                    '-e',
                    '/home/foo[deps]',
                ],
                shell=False,
            ),
            mocker.call([docker_path, 'exec', f'dd_{integration}_{environment}', 'echo', 'hello world2'], shell=False),
            mocker.call(
                [docker_path, 'restart', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_apt_mirror_not_reset_on_windows_container(self, app, temp_dir, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'docker_platform': 'windows', 'start_commands': ['echo "hello world"']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert apt_mirror_reset_call(mocker, docker_path, f'dd_{integration}_{environment}') not in run.call_args_list
        assert (
            mocker.call([docker_path, 'exec', f'dd_{integration}_{environment}', 'echo', 'hello world'], shell=False)
            in run.call_args_list
        )

    def test_apt_mirror_not_reset_without_lifecycle_commands(self, app, temp_dir, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'

        agent = DockerAgent(app, get_integration(integration), environment, {}, config_file)
        agent.start(agent_build='', local_packages={}, env_vars={})

        assert apt_mirror_reset_call(mocker, docker_path, f'dd_{integration}_{environment}') not in run.call_args_list

    def test_retries_apt_update_on_exit_code_100(self, app, temp_dir, get_integration, docker_path, mocker):
        run = mocker.patch(
            'subprocess.run',
            side_effect=[
                mocker.MagicMock(returncode=0),  # docker pull
                mocker.MagicMock(returncode=0),  # docker run
                mocker.MagicMock(returncode=0),  # apt mirror reset
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # attempt 1
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # attempt 2
                mocker.MagicMock(returncode=0),  # attempt 3
                mocker.MagicMock(returncode=0),  # docker restart
            ],
        )

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'cassandra_nodetool'
        environment = 'py3.13-3.11'
        container = f'dd_{integration}_{environment}'
        metadata = {'start_commands': ['apt-get update']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        with stamina.set_testing(True, attempts=APT_RETRY_ATTEMPTS, cap=True):
            agent.start(agent_build='', local_packages={}, env_vars={})

        exec_calls = [call for call in run.call_args_list if call.args[0][1] == 'exec']
        assert exec_calls == [
            apt_mirror_reset_call(mocker, docker_path, container),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'update'], shell=False),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'update'], shell=False),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'update'], shell=False),
        ]
        assert mocker.call([docker_path, 'logs', container], shell=False, check=False) not in run.call_args_list

    def test_retries_apt_install_with_index_refresh_on_exit_code_100(
        self, app, temp_dir, get_integration, docker_path, mocker
    ):
        run = mocker.patch(
            'subprocess.run',
            side_effect=[
                mocker.MagicMock(returncode=0),  # docker pull
                mocker.MagicMock(returncode=0),  # docker run
                mocker.MagicMock(returncode=0),  # apt mirror reset
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # install attempt 1 (stale index 404)
                mocker.MagicMock(returncode=0),  # refresh apt-get update before attempt 2
                mocker.MagicMock(returncode=0),  # install attempt 2
                mocker.MagicMock(returncode=0),  # docker restart
            ],
        )

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'cassandra_nodetool'
        environment = 'py3.13-4.1'
        container = f'dd_{integration}_{environment}'
        metadata = {'start_commands': ['apt-get install -y docker.io']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        with stamina.set_testing(True, attempts=APT_RETRY_ATTEMPTS, cap=True):
            agent.start(agent_build='', local_packages={}, env_vars={})

        exec_calls = [call for call in run.call_args_list if call.args[0][1] == 'exec']
        assert exec_calls == [
            apt_mirror_reset_call(mocker, docker_path, container),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'install', '-y', 'docker.io'], shell=False),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'update'], shell=False),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'install', '-y', 'docker.io'], shell=False),
        ]

    def test_apt_install_retry_skips_install_when_index_refresh_exits_100(
        self, app, temp_dir, get_integration, docker_path, mocker
    ):
        run = mocker.patch(
            'subprocess.run',
            side_effect=[
                mocker.MagicMock(returncode=0),  # docker pull
                mocker.MagicMock(returncode=0),  # docker run
                mocker.MagicMock(returncode=0),  # apt mirror reset
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # install attempt 1
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # refresh before attempt 2 fails
                mocker.MagicMock(returncode=0),  # refresh before attempt 3 succeeds
                mocker.MagicMock(returncode=0),  # install attempt 3 succeeds
                mocker.MagicMock(returncode=0),  # docker restart
            ],
        )

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'cassandra_nodetool'
        environment = 'py3.13-4.1'
        container = f'dd_{integration}_{environment}'
        metadata = {'start_commands': ['apt install -y build-essential']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        with stamina.set_testing(True, attempts=APT_RETRY_ATTEMPTS, cap=True):
            agent.start(agent_build='', local_packages={}, env_vars={})

        exec_calls = [call for call in run.call_args_list if call.args[0][1] == 'exec']
        assert exec_calls == [
            apt_mirror_reset_call(mocker, docker_path, container),
            mocker.call([docker_path, 'exec', container, 'apt', 'install', '-y', 'build-essential'], shell=False),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'update'], shell=False),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'update'], shell=False),
            mocker.call([docker_path, 'exec', container, 'apt', 'install', '-y', 'build-essential'], shell=False),
        ]

    def test_apt_retry_exhaustion_shows_logs_once_and_raises(self, app, temp_dir, get_integration, docker_path, mocker):
        run = mocker.patch(
            'subprocess.run',
            side_effect=[
                mocker.MagicMock(returncode=0),  # docker pull
                mocker.MagicMock(returncode=0),  # docker run
                mocker.MagicMock(returncode=0),  # apt mirror reset
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # attempt 1
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # attempt 2
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # attempt 3
                mocker.MagicMock(returncode=0),  # docker logs
            ],
        )

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'cassandra_nodetool'
        environment = 'py3.13-3.11'
        container = f'dd_{integration}_{environment}'
        metadata = {'start_commands': ['apt-get update']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        with stamina.set_testing(True, attempts=APT_RETRY_ATTEMPTS, cap=True):
            with pytest.raises(RuntimeError, match=f'Unable to run start-up command in Agent container `{container}`'):
                agent.start(agent_build='', local_packages={}, env_vars={})

        update_calls = [call for call in run.call_args_list if call.args[0][-2:] == ['apt-get', 'update']]
        logs_calls = [call for call in run.call_args_list if call.args[0][1] == 'logs']
        assert len(update_calls) == APT_RETRY_ATTEMPTS
        assert logs_calls == [mocker.call([docker_path, 'logs', container], shell=False, check=False)]

    @pytest.mark.parametrize(
        'command, exit_code',
        [
            pytest.param('apt-get update', 2, id='apt non-100 exit code'),
            pytest.param('echo "hello world"', APT_TRANSIENT_EXIT_CODE, id='non-apt exit code 100'),
        ],
    )
    def test_does_not_retry_non_transient_or_non_apt_failure(
        self, app, temp_dir, get_integration, docker_path, mocker, command, exit_code
    ):
        run = mocker.patch(
            'subprocess.run',
            side_effect=[
                mocker.MagicMock(returncode=0),  # docker pull
                mocker.MagicMock(returncode=0),  # docker run
                mocker.MagicMock(returncode=0),  # apt mirror reset
                mocker.MagicMock(returncode=exit_code),  # single attempt
                mocker.MagicMock(returncode=0),  # docker logs
            ],
        )

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'postgres'
        environment = 'py3.12'
        container = f'dd_{integration}_{environment}'
        metadata = {'start_commands': [command]}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        with stamina.set_testing(True, attempts=APT_RETRY_ATTEMPTS, cap=True):
            with pytest.raises(RuntimeError, match=f'Unable to run start-up command in Agent container `{container}`'):
                agent.start(agent_build='', local_packages={}, env_vars={})

        exec_calls = [call for call in run.call_args_list if call.args[0][1] == 'exec']
        assert len(exec_calls) == 2  # mirror reset + single lifecycle attempt

    def test_retries_post_install_shell_wrapped_apt_command(self, app, temp_dir, get_integration, docker_path, mocker):
        run = mocker.patch(
            'subprocess.run',
            side_effect=[
                mocker.MagicMock(returncode=0),  # docker pull
                mocker.MagicMock(returncode=0),  # docker run
                mocker.MagicMock(returncode=0),  # apt mirror reset
                mocker.MagicMock(returncode=APT_TRANSIENT_EXIT_CODE),  # attempt 1
                mocker.MagicMock(returncode=0),  # refresh apt-get update
                mocker.MagicMock(returncode=0),  # attempt 2
                mocker.MagicMock(returncode=0),  # docker restart
            ],
        )

        config_file = temp_dir / 'config' / 'config.yaml'
        config_file.parent.mkdir()
        config_file.touch()

        integration = 'mapr'
        environment = 'py3.13'
        container = f'dd_{integration}_{environment}'
        cmd = 'sh -c "DEBIAN_FRONTEND=noninteractive apt-get -y install gcc"'
        metadata = {'post_install_commands': [cmd]}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, config_file)
        with stamina.set_testing(True, attempts=APT_RETRY_ATTEMPTS, cap=True):
            agent.start(agent_build='', local_packages={}, env_vars={})

        exec_calls = [call for call in run.call_args_list if call.args[0][1] == 'exec']
        assert exec_calls == [
            apt_mirror_reset_call(mocker, docker_path, container),
            mocker.call(
                [docker_path, 'exec', container, 'sh', '-c', 'DEBIAN_FRONTEND=noninteractive apt-get -y install gcc'],
                shell=False,
            ),
            mocker.call([docker_path, 'exec', container, 'apt-get', 'update'], shell=False),
            mocker.call(
                [docker_path, 'exec', container, 'sh', '-c', 'DEBIAN_FRONTEND=noninteractive apt-get -y install gcc'],
                shell=False,
            ),
        ]


class TestStop:
    def test_basic(self, app, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, Path('config.yaml'))
        agent.stop()

        assert run.call_args_list == [
            mocker.call(
                [docker_path, 'stop', '-t', '0', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
            mocker.call(
                [docker_path, 'rm', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]

    def test_stop_commands(self, app, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'stop_commands': ['echo "hello world"']}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, Path('config.yaml'))
        agent.stop()

        assert run.call_args_list == [
            mocker.call([docker_path, 'exec', f'dd_{integration}_{environment}', 'echo', 'hello world'], shell=False),
            mocker.call(
                [docker_path, 'stop', '-t', '0', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
            mocker.call(
                [docker_path, 'rm', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]


class TestRestart:
    def test_basic(self, app, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, Path('config.yaml'))
        agent.restart()

        assert run.call_args_list == [
            mocker.call(
                [docker_path, 'restart', f'dd_{integration}_{environment}'],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ),
        ]


class TestInvoke:
    def test_basic(self, app, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, Path('config.yaml'))
        agent.invoke(['check', 'postgres'])

        assert run.call_args_list == [
            mocker.call(
                [docker_path, 'exec', f'dd_{integration}_{environment}', 'agent', 'check', 'postgres'],
                shell=False,
                check=True,
            ),
        ]

    def test_with_env_vars(self, app, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, Path('config.yaml'))
        agent.invoke(['check', 'postgres'], env_vars={'FOO': 'bar', 'BAZ': 'qux'})

        assert run.call_args_list == [
            mocker.call(
                [
                    docker_path,
                    'exec',
                    '-e',
                    'FOO=bar',
                    '-e',
                    'BAZ=qux',
                    f'dd_{integration}_{environment}',
                    'agent',
                    'check',
                    'postgres',
                ],
                shell=False,
                check=True,
            ),
        ]


class TestEnterShell:
    def test_linux_container(self, app, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))
        mocker.patch('sys.stdout', return_value=mocker.MagicMock(isatty=lambda: True))

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, Path('config.yaml'))
        agent.enter_shell()

        assert run.call_args_list == [
            mocker.call(
                [docker_path, 'exec', '-it', f'dd_{integration}_{environment}', 'bash'],
                shell=False,
                check=True,
            ),
        ]

    def test_windows_container(self, app, get_integration, docker_path, mocker):
        run = mocker.patch('subprocess.run', return_value=mocker.MagicMock(returncode=0))
        mocker.patch('sys.stdout', return_value=mocker.MagicMock(isatty=lambda: True))

        integration = 'postgres'
        environment = 'py3.12'
        metadata = {'docker_platform': 'windows'}

        agent = DockerAgent(app, get_integration(integration), environment, metadata, Path('config.yaml'))
        agent.enter_shell()

        assert run.call_args_list == [
            mocker.call(
                [docker_path, 'exec', '-it', f'dd_{integration}_{environment}', 'cmd'],
                shell=False,
                check=True,
            ),
        ]


def test_find_free_cmd_port_skips_ports_in_use(mocker):
    with ExitStack() as stack:
        candidates = []
        for port in CMD_PORT_RANGE:
            s = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            try:
                s.bind(('127.0.0.1', port))
            except OSError:
                continue

            candidates.append((port, s))
            if len(candidates) == 2:
                break

        (busy_port, _), (open_port, open_socket) = candidates
        open_socket.close()
        mocker.patch('random.sample', return_value=[busy_port, open_port])

        assert _find_free_cmd_port() == open_port


@pytest.mark.requires_linux
@pytest.mark.parametrize(
    'initial_sources, expected_sources',
    [
        pytest.param(
            (
                'Types: deb\n'
                'URIs: http://archive.ubuntu.com/ubuntu http://mirror.leaseweb.net/ubuntu\n'
                'Suites: noble noble-updates noble-backports\n'
                'Components: main universe restricted multiverse\n'
                'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n'
                '\n'
                'Types: deb\n'
                'URIs: http://archive.ubuntu.com/ubuntu http://mirror.leaseweb.net/ubuntu\n'
                'Suites: noble-security\n'
                'Components: main universe restricted multiverse\n'
            ),
            (
                'Types: deb\n'
                f'URIs: {APT_MIRROR}\n'
                'Suites: noble noble-updates noble-backports\n'
                'Components: main universe restricted multiverse\n'
                'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n'
                '\n'
                'Types: deb\n'
                f'URIs: {APT_MIRROR}\n'
                'Suites: noble-security\n'
                'Components: main universe restricted multiverse\n'
            ),
            id='amd64 multi-URI ubuntu.sources',
        ),
        pytest.param(
            (
                'Types: deb\n'
                'URIs: http://ports.ubuntu.com/ubuntu-ports http://mirror.leaseweb.net/ubuntu-ports\n'
                'Suites: noble noble-updates\n'
                'Components: main universe\n'
            ),
            (f'Types: deb\nURIs: {APT_PORTS_MIRROR}\nSuites: noble noble-updates\nComponents: main universe\n'),
            id='arm64 multi-URI ports ubuntu.sources',
        ),
        pytest.param(
            (
                '# URIs: http://archive.ubuntu.com/ubuntu http://mirror.leaseweb.net/ubuntu\n'
                'Types: deb\n'
                'URIs: http://us-west-2.ec2.archive.ubuntu.com/ubuntu http://archive.ubuntu.com/ubuntu\n'
                'Suites: noble\n'
                '\n'
                'Types: deb\n'
                'URIs: http://security.ubuntu.com/ubuntu/\n'
                'Suites: noble-security\n'
                '\n'
                'Types: deb\n'
                'URIs: https://packages.example.com/apt\n'
                'Suites: stable\n'
            ),
            (
                '# URIs: http://archive.ubuntu.com/ubuntu http://mirror.leaseweb.net/ubuntu\n'
                'Types: deb\n'
                f'URIs: {APT_MIRROR}\n'
                'Suites: noble\n'
                '\n'
                'Types: deb\n'
                f'URIs: {APT_MIRROR}\n'
                'Suites: noble-security\n'
                '\n'
                'Types: deb\n'
                'URIs: https://packages.example.com/apt\n'
                'Suites: stable\n'
            ),
            id='regional EC2, security, comment, and third-party stanza',
        ),
    ],
)
def test_apt_mirror_reset_script_rewrites_deb822_and_mirrorlists(tmp_path, initial_sources, expected_sources):
    mirrorlist_main = tmp_path / 'mirrorlist.main'
    mirrorlist_ports = tmp_path / 'mirrorlist.ports'
    ubuntu_sources = tmp_path / 'ubuntu.sources'

    mirrorlist_main.write_text('http://us-east-1.ec2.archive.ubuntu.com/ubuntu\nhttp://mirror.leaseweb.net/ubuntu\n')
    mirrorlist_ports.write_text('http://us-west-2.ec2.ports.ubuntu.com/ubuntu-ports\n')
    ubuntu_sources.write_text(initial_sources)

    script = _apt_mirror_reset_script(
        mirrorlist_file=str(mirrorlist_main),
        ports_mirrorlist_file=str(mirrorlist_ports),
        deb822_sources_file=str(ubuntu_sources),
    )
    result = subprocess.run(['sh', '-c', script], check=False, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert mirrorlist_main.read_text() == f'{APT_MIRROR}\n'
    assert mirrorlist_ports.read_text() == f'{APT_PORTS_MIRROR}\n'
    assert ubuntu_sources.read_text() == expected_sources


@pytest.mark.requires_linux
def test_apt_mirror_reset_script_succeeds_when_files_absent(tmp_path):
    script = _apt_mirror_reset_script(
        mirrorlist_file=str(tmp_path / 'missing.main'),
        ports_mirrorlist_file=str(tmp_path / 'missing.ports'),
        deb822_sources_file=str(tmp_path / 'missing.sources'),
    )
    result = subprocess.run(['sh', '-c', script], check=False, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    'raw_command, expected',
    [
        pytest.param('apt-get update', 'update', id='apt-get update'),
        pytest.param('apt update', 'update', id='apt update'),
        pytest.param('apt-get -qq -o Acquire::Retries=1 update', 'update', id='apt-get update with options'),
        pytest.param('/usr/bin/apt-get update', 'update', id='absolute apt-get update'),
        pytest.param('env DEBIAN_FRONTEND=noninteractive apt-get update', 'update', id='env apt-get update'),
        pytest.param('sh -c "apt-get update"', 'update', id='sh -c apt-get update'),
        pytest.param(
            'apt-get install -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" -y docker.io',
            'other',
            id='apt-get install docker.io',
        ),
        pytest.param(
            'apt install -y --no-install-recommends build-essential python3-dev libpq-dev',
            'other',
            id='apt install build-essential',
        ),
        pytest.param(
            'sh -c "DEBIAN_FRONTEND=noninteractive apt-get -o Dpkg::Options::=\\"--force-confdef\\" -y install gcc"',
            'other',
            id='sh -c apt-get install',
        ),
        pytest.param(
            'bash -c "yes | DEBIAN_FRONTEND=noninteractive apt install -y postfix"',
            'other',
            id='bash -c piped apt install',
        ),
        pytest.param('echo "hello world"', None, id='echo'),
        pytest.param('pip install duckdb==1.1.1', None, id='pip install'),
        pytest.param('bash /tmp/start_commands.sh', None, id='shell script file'),
        pytest.param('sh -c "echo apt-get update"', None, id='echo mentioning apt-get'),
    ],
)
def test_apt_command_kind(raw_command, expected):
    assert _apt_command_kind(shlex.split(raw_command)) == expected
