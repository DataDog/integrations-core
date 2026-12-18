# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import itertools
import os
import shlex
import socket
import subprocess
from contextlib import ExitStack

import pytest

from ddev.e2e.agent.docker import (
    APT_FAILURE_CODE,
    APT_MIRROR,
    APT_MIRRORLIST_FILE,
    APT_RETRY_DELAYS,
    CMD_PORT_RANGE,
    DockerAgent,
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
            f'test -f {APT_MIRRORLIST_FILE} && echo {APT_MIRROR} > {APT_MIRRORLIST_FILE}',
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

    @staticmethod
    def _make_apt_retry_agent(app, temp_dir, get_integration, command, *, metadata=None):
        agent_metadata = {'start_commands': [command], **(metadata or {})}
        return DockerAgent(app, get_integration('postgres'), 'py3.13', agent_metadata, temp_dir / 'c.yaml')

    @staticmethod
    def _patch_exec_results(mocker, container_name, results_by_cmd):
        mirror_reset_cmd = ['sh', '-c', f'test -f {APT_MIRRORLIST_FILE} && echo {APT_MIRROR} > {APT_MIRRORLIST_FILE}']
        queues = {tuple(cmd): iter(codes) for cmd, codes in results_by_cmd.items()}
        recorded_execs: list[list[str]] = []

        def fake_run(argv, **_kwargs):
            if len(argv) >= 2 and argv[1] == 'exec' and container_name in argv:
                inner = argv[argv.index(container_name) + 1 :]
                if inner != mirror_reset_cmd:
                    recorded_execs.append(inner)
                    queue = queues.get(tuple(inner))
                    if queue is not None:
                        return mocker.MagicMock(returncode=next(queue))
            return mocker.MagicMock(returncode=0)

        run = mocker.patch('subprocess.run', side_effect=fake_run)
        return run, recorded_execs

    @pytest.mark.parametrize(
        'command, expected_execs',
        [
            pytest.param('apt-get update', [['apt-get', 'update'], ['apt-get', 'update']], id='update'),
            pytest.param(
                'apt-get install -y docker.io',
                [
                    ['apt-get', 'install', '-y', 'docker.io'],
                    ['apt-get', 'update'],
                    ['apt-get', 'install', '-y', 'docker.io'],
                ],
                id='install refreshes index',
            ),
            pytest.param(
                'bash -c "apt-get update && apt-get install -y docker.io"',
                [
                    ['bash', '-c', 'apt-get update && apt-get install -y docker.io'],
                    ['bash', '-c', 'apt-get update && apt-get install -y docker.io'],
                ],
                id='shell command already updates index',
            ),
        ],
    )
    def test_retries_apt_on_exit_code_100(self, app, temp_dir, get_integration, mocker, command, expected_execs):
        sleep = mocker.patch('ddev.e2e.agent.docker.time.sleep')
        display_warning = mocker.spy(app, 'display_warning')
        agent = self._make_apt_retry_agent(app, temp_dir, get_integration, command)
        _, recorded_execs = self._patch_exec_results(
            mocker, agent.get_id(), {tuple(shlex.split(command)): [APT_FAILURE_CODE, 0]}
        )

        agent.start(agent_build='', local_packages={}, env_vars={})

        assert recorded_execs == expected_execs
        sleep.assert_called_once_with(APT_RETRY_DELAYS[0])
        display_warning.assert_called_once_with(
            f'APT exited with code {APT_FAILURE_CODE} (generic APT failure, may not be transient); '
            f'retrying in {APT_RETRY_DELAYS[0]}s'
        )

    def test_warns_when_pre_retry_apt_update_fails(self, app, temp_dir, get_integration, mocker):
        sleep = mocker.patch('ddev.e2e.agent.docker.time.sleep')
        display_warning = mocker.spy(app, 'display_warning')
        command = 'apt-get install -y docker.io'
        agent = self._make_apt_retry_agent(app, temp_dir, get_integration, command)
        _, recorded_execs = self._patch_exec_results(
            mocker,
            agent.get_id(),
            {
                tuple(shlex.split(command)): [APT_FAILURE_CODE, 0],
                ('apt-get', 'update'): [APT_FAILURE_CODE],
            },
        )

        agent.start(agent_build='', local_packages={}, env_vars={})

        assert recorded_execs == [
            ['apt-get', 'install', '-y', 'docker.io'],
            ['apt-get', 'update'],
            ['apt-get', 'install', '-y', 'docker.io'],
        ]
        sleep.assert_called_once_with(APT_RETRY_DELAYS[0])
        assert display_warning.call_args_list == [
            mocker.call(
                f'APT exited with code {APT_FAILURE_CODE} (generic APT failure, may not be transient); '
                f'retrying in {APT_RETRY_DELAYS[0]}s'
            ),
            mocker.call(f'apt-get update before retry failed (code: {APT_FAILURE_CODE})'),
        ]

    @pytest.mark.parametrize(
        'command, metadata, exit_code, expected_attempts',
        [
            pytest.param('apt-get update', None, APT_FAILURE_CODE, 1 + len(APT_RETRY_DELAYS), id='exhausted'),
            pytest.param('apt-get update', None, 2, 1, id='non-100'),
            pytest.param('echo "hello"', None, APT_FAILURE_CODE, 1, id='non-apt'),
            pytest.param('apt-get update', {'docker_platform': 'windows'}, APT_FAILURE_CODE, 1, id='windows'),
        ],
    )
    def test_apt_retry_failure_paths(
        self, app, temp_dir, get_integration, mocker, command, metadata, exit_code, expected_attempts
    ):
        sleep = mocker.patch('ddev.e2e.agent.docker.time.sleep')
        display_warning = mocker.spy(app, 'display_warning')
        agent = self._make_apt_retry_agent(app, temp_dir, get_integration, command, metadata=metadata)
        target_argv = shlex.split(command)
        run, recorded_execs = self._patch_exec_results(
            mocker, agent.get_id(), {tuple(target_argv): itertools.repeat(exit_code)}
        )

        with pytest.raises(RuntimeError, match='Unable to run start-up command'):
            agent.start(agent_build='', local_packages={}, env_vars={})

        assert recorded_execs == [target_argv] * expected_attempts
        assert sum(call.args[0][1] == 'logs' for call in run.call_args_list) == 1
        assert sleep.call_args_list == [mocker.call(d) for d in APT_RETRY_DELAYS[: expected_attempts - 1]]
        assert display_warning.call_count == expected_attempts - 1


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
