# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import os
import re
import sys
from contextlib import AbstractContextManager, contextmanager, nullcontext
from functools import cache, cached_property, partial
from typing import TYPE_CHECKING, Callable, Type

import stamina

from ddev.e2e.agent.image import normalize_agent_image_name
from ddev.e2e.agent.interface import AgentInterface
from ddev.utils.structures import EnvVars

if TYPE_CHECKING:
    import subprocess

    from ddev.utils.fs import Path

# Agent images built in CI configure APT with either a legacy mirrorlist (< 24.04) or a deb822
# `ubuntu.sources` file (>= 24.04) listing multiple space-separated `URIs:`. In deb822, multiple
# `URIs:` are independent sources rather than failover mirrors, so `apt-get update` fails if any
# listed mirror is mid-sync or stalls. Normalize both formats to the canonical Ubuntu archive.
APT_MIRRORLIST_FILE = '/etc/apt/mirrorlist.main'
APT_DEB822_SOURCES_FILE = '/etc/apt/sources.list.d/ubuntu.sources'
APT_MIRROR = 'http://archive.ubuntu.com/ubuntu'
APT_PORTS_MIRROR = 'http://ports.ubuntu.com/ubuntu-ports'

APT_TRANSIENT_EXIT_CODE = 100
APT_RETRY_ATTEMPTS = 3
APT_RETRY_WAIT_INITIAL = 5.0
APT_RETRY_WAIT_MAX = 15.0
APT_COMMAND_RE = re.compile(r'(?:^|[;&|]\s*|["\'])(?:\w+=\S*\s+)*(?:/usr/bin/)?apt(?:-get)?\b')

CMD_PORT_RANGE = range(20000, 32768)
CMD_PORT_ATTEMPTS = 100


class TransientAptError(Exception):
    """Raised when an APT lifecycle command exits with code 100 and should be retried."""


@contextmanager
def disable_integration_before_install(config_file):
    """
    Disable integration by renaming the config to "conf.yaml.example".

    As we exit the context manager we rename it back to "conf.yaml" to re-enable the integration.
    """

    old = config_file.name
    new = config_file.rename(config_file.parent / (config_file.name + ".example"))
    yield
    new.rename(config_file.parent / old)


class DockerAgent(AgentInterface):
    build_config_key = 'docker'

    @cached_property
    def _isatty(self) -> bool:
        isatty: Callable[[], bool] | None = getattr(sys.stdout, 'isatty', None)
        if isatty is not None:
            try:
                return isatty()
            except ValueError:
                pass

        return False

    @cached_property
    def _container_name(self) -> str:
        return f'dd_{super().get_id()}'

    @cached_property
    def _is_windows_container(self) -> bool:
        return self.metadata.get('docker_platform') == 'windows'

    @cached_property
    def _package_mount_dir(self) -> str:
        return 'C:\\Users\\ContainerAdministrator\\' if self._is_windows_container else '/home/'

    @cached_property
    def _config_mount_dir(self) -> str:
        return (
            f'C:\\ProgramData\\Datadog\\conf.d\\{self.integration.name}.d'
            if self._is_windows_container
            else f'/etc/datadog-agent/conf.d/{self.integration.name}.d'
        )

    @cached_property
    def _python_path(self) -> str:
        return (
            f'C:\\Program Files\\Datadog\\Datadog Agent\\embedded{self.python_version[0]}\\python.exe'
            if self._is_windows_container
            else f'/opt/datadog-agent/embedded/bin/python{self.python_version[0]}'
        )

    def _format_command(self, command: list[str], *, env_vars: dict[str, str] | None = None) -> list[str]:
        cmd = ['docker', 'exec']
        if self._isatty:
            cmd.append('-it')
        for key, value in (env_vars or {}).items():
            cmd.extend(['-e', f'{key}={value}'])
        cmd.append(self._container_name)

        if command[0] == 'pip':
            command = command[1:]
            cmd.extend([self._python_path, '-m', 'pip'])

        cmd.extend(command)
        return cmd

    def _captured_process(self, command: list[str]) -> subprocess.CompletedProcess:
        return self._run_command(
            command, stdout=self.platform.modules.subprocess.PIPE, stderr=self.platform.modules.subprocess.STDOUT
        )

    def _run_command(self, command: list[str], **kwargs) -> subprocess.CompletedProcess:
        with EnvVars({'DOCKER_CLI_HINTS': 'false'}):
            return self.platform.run_command(command, **kwargs)

    def _execute_lifecycle_command(
        self,
        command: list[str],
        start_message: str,
        end_message_prefix: str,
        error_message: str,
        *,
        retry_apt: bool = False,
        refresh_apt: bool = False,
    ) -> None:
        """
        Execute a lifecycle command and display status messages.

        :param command: The command to execute.
        :param start_message: The message to display before the command starts.
        :param end_message_prefix: The prefix for the message displayed after the command finishes.
                                   The full message will be "{prefix} {status} (code: {code})".
        :param error_message: The error message to raise if the command fails.
        :param retry_apt: Retry exit code 100 with bounded backoff on Linux containers.
        :param refresh_apt: Run `apt-get update` before retrying a failed install command.
        """
        self.app.display_header(start_message)
        return_code = self._run_lifecycle_command(command, retry_apt=retry_apt, refresh_apt=refresh_apt)

        text_style = self.app._style_level_error if return_code else self.app._style_level_success
        status_text = 'failed' if return_code else 'succeeded'
        self.app.display_header(
            f'{end_message_prefix} {status_text} (code: {return_code})',
            text_style=text_style,
            characters='.',
        )

        if return_code:
            self._show_logs()
            raise RuntimeError(error_message)

    def _run_lifecycle_command(self, command: list[str], *, retry_apt: bool, refresh_apt: bool) -> int:
        if not retry_apt or self._is_windows_container:
            return self._run_command(command).returncode

        return_code = 0
        try:
            for attempt in stamina.retry_context(
                on=TransientAptError,
                attempts=APT_RETRY_ATTEMPTS,
                timeout=None,
                wait_initial=APT_RETRY_WAIT_INITIAL,
                wait_max=APT_RETRY_WAIT_MAX,
            ):
                with attempt:
                    if attempt.num > 1:
                        self.app.display_warning(
                            f'Retrying APT command after exit code {APT_TRANSIENT_EXIT_CODE} '
                            f'(attempt {attempt.num}/{APT_RETRY_ATTEMPTS})'
                        )
                        if refresh_apt:
                            self._run_command(self._format_command(['apt-get', 'update']))
                    return_code = self._run_command(command).returncode
                    if return_code == APT_TRANSIENT_EXIT_CODE:
                        raise TransientAptError(f'APT command exited with code {return_code}')
        except TransientAptError:
            pass

        return return_code

    def _reset_apt_mirror(self) -> None:
        """
        Normalize the Agent image's APT mirror configuration to the canonical Ubuntu archive.

        Handles both legacy mirrorlists (`< 24.04`) and deb822 `ubuntu.sources` (`>= 24.04`).
        Best effort: missing files are left untouched and failures are ignored.
        """
        self._captured_process(self._format_command(['sh', '-c', _apt_mirror_reset_script()]))

    def _show_logs(self, *, check: bool = False) -> None:
        self._run_command(['docker', 'logs', self._container_name], check=check)

    def show_logs(self) -> None:
        self._show_logs(check=True)

    def get_id(self) -> str:
        return self._container_name

    def start(self, *, agent_build: str | None, local_packages: dict[Path, str], env_vars: dict[str, str]) -> None:
        from ddev.e2e.agent.constants import AgentEnvVars

        agent_build = normalize_agent_image_name(
            agent_build, self.python_version[0], self.metadata.get('use_jmx', False)
        )

        env_vars = env_vars.copy()

        # Containerized agents require an API key to start
        if AgentEnvVars.API_KEY not in env_vars:
            # This fake key must be the proper length
            env_vars[AgentEnvVars.API_KEY] = 'a' * 32

        # Set Agent hostname for CI
        env_vars[AgentEnvVars.HOSTNAME] = _get_hostname()

        docker_network = self.metadata.get('docker_network')
        if docker_network and docker_network.startswith('container:'):
            raise ValueError('Docker network modes that share another container network namespace are not supported')
        if self._is_windows_container and docker_network:
            raise ValueError('Custom Docker networks are not supported for Windows Agent containers')

        uses_host_network = not docker_network or docker_network == 'host'
        if uses_host_network:
            env_vars[AgentEnvVars.CMD_PORT] = str(_find_free_cmd_port())

        # Disable trace Agent by default (can be overridden by user-provided env_vars)
        env_vars.setdefault(AgentEnvVars.APM_ENABLED, 'false')

        # Set up telemetry
        env_vars.setdefault(AgentEnvVars.TELEMETRY_ENABLED, '1')
        env_vars.setdefault(AgentEnvVars.EXPVAR_PORT, '5000')

        # Disable Agent telemetry by default so E2E Agents do not pollute COAT stats
        env_vars.setdefault(AgentEnvVars.AGENT_TELEMETRY_ENABLED, 'false')

        if (proxy_data := self.metadata.get('proxy')) is not None:
            if (http_proxy := proxy_data.get('http')) is not None:
                env_vars[AgentEnvVars.PROXY_HTTP] = http_proxy
            if (https_proxy := proxy_data.get('https')) is not None:
                env_vars[AgentEnvVars.PROXY_HTTPS] = https_proxy

        volumes = []

        if not self._is_windows_container:
            volumes.append('/proc:/host/proc')

        ensure_local_pkg: Type[AbstractContextManager] | Callable[[], AbstractContextManager] = nullcontext
        # Only mount the volume if the initial configuration is not set to `None`.
        # As an example, the way SNMP does autodiscovery is that the Agent writes what its listener detects
        # in `auto_conf.yaml`. The issue is we mount the entire config directory so changes are always in
        # sync and, unlike other integrations that support autodiscovery, that file doesn't already exist.
        # For that setup it seems the Agent cannot write to a file that does not already exist inside a
        # directory that is mounted.
        if self.config_file.is_file():
            volumes.append(f'{self.config_file.parent}:{self._config_mount_dir}')
            if local_packages:
                # We only want to enable the integration after we install it from a local package.
                # That's because we've come across cases where the integration shipped with the agent image crashes
                # the agent container before we can install a local version that contains a fix.
                # We disable it when we start the agent container, then re-enable it before we restart the container
                # which by then has the version from a local package.
                ensure_local_pkg = partial(disable_integration_before_install, self.config_file)

        # It is safe to assume that the directory name is unique across all repos
        for local_package in local_packages:
            volumes.append(f'{local_package}:{self._package_mount_dir}{local_package.name}')

        volumes.extend(self.metadata.get('docker_volumes', []))

        if self.platform.windows and not self._is_windows_container:
            for i, volume in enumerate(volumes):
                parts = volume.split(':')
                possible_file = ':'.join(parts[:2])
                if os.path.isfile(possible_file):
                    # Workaround for https://github.com/moby/moby/issues/30555
                    vm_file = possible_file.replace(':', '', 1).replace('\\', '/')
                    remaining = ':'.join(parts[2:])
                    volumes[i] = f'/{vm_file}:{remaining}'

        if os.getenv('DDEV_E2E_DOCKER_NO_PULL') != '1':
            self.__pull_image(agent_build)

        command = [
            'docker',
            'run',
            # Keep it up
            '-d',
            # Ensure consistent naming
            '--name',
            self._container_name,
        ]

        # Ensure access to host network
        #
        # Windows containers accessing the host network must use `docker.for.win.localhost` or `host.docker.internal`:
        # https://docs.docker.com/docker-for-windows/networking/#use-cases-and-workarounds
        if not self._is_windows_container:
            command.extend(['--network', docker_network or 'host'])

        for volume in volumes:
            command.extend(['-v', volume])

        # Any environment variables passed to the start command in addition to the default ones
        for key, value in sorted(env_vars.items()):
            command.extend(['-e', f'{key}={value}'])

        for cap in self.metadata.get('cap_add', []):
            command.extend(['--cap-add', cap])

        # The docker `--add-host` command will reliably create entries in the `/etc/hosts` file,
        # otherwise, edits to that file will be overwritten on container restarts
        for host, ip in self.metadata.get('custom_hosts', []):
            command.extend(['--add-host', f'{host}:{ip}'])

        if dogstatsd_port := env_vars.get(AgentEnvVars.DOGSTATSD_PORT):
            command.extend(['-p', f'{dogstatsd_port}:{dogstatsd_port}/udp'])

        # The chosen tag
        command.append(agent_build)

        start_commands = self.metadata.get('start_commands', [])
        post_install_commands = self.metadata.get('post_install_commands', [])
        with ensure_local_pkg():
            self._initialize(command, local_packages, start_commands, post_install_commands)

        if local_packages or start_commands or post_install_commands:
            self.restart()

    def _initialize(self, command, local_packages, start_commands, post_install_commands):
        process = self._captured_process(command)
        if process.returncode:
            raise RuntimeError(
                f'Unable to start Agent container `{self._container_name}`: {process.stdout.decode("utf-8")}'
            )

        if not self._is_windows_container and (start_commands or post_install_commands):
            self._reset_apt_mirror()

        if start_commands:
            for start_command in start_commands:
                formatted_command = self._format_command(self.platform.modules.shlex.split(start_command))
                retry_apt = not self._is_windows_container and bool(APT_COMMAND_RE.search(start_command))
                self._execute_lifecycle_command(
                    formatted_command,
                    f'Running start-up command: {start_command}',
                    'Start-up command',
                    f'Unable to run start-up command in Agent container `{self._container_name}`\n',
                    retry_apt=retry_apt,
                    refresh_apt=retry_apt and 'update' not in start_command.split(),
                )

        if local_packages:
            base_pip_command = self._format_command(
                [self._python_path, '-m', 'pip', 'install', '--disable-pip-version-check', '-e']
            )
            for local_package, features in local_packages.items():
                package_mount = f'{self._package_mount_dir}{local_package.name}{features}'
                self._execute_lifecycle_command(
                    [*base_pip_command, package_mount],
                    f'Installing local package: {local_package.name}{features}',
                    'Package installation',
                    f'Unable to install package `{local_package.name}` in Agent container `{self._container_name}`',
                )

        if post_install_commands:
            for post_install_command in post_install_commands:
                formatted_command = self._format_command(self.platform.modules.shlex.split(post_install_command))
                retry_apt = not self._is_windows_container and bool(APT_COMMAND_RE.search(post_install_command))
                self._execute_lifecycle_command(
                    formatted_command,
                    f'Running post-install command: {post_install_command}',
                    'Post-install command',
                    f'Unable to run post-install command in Agent container `{self._container_name}`',
                    retry_apt=retry_apt,
                    refresh_apt=retry_apt and 'update' not in post_install_command.split(),
                )

    def stop(self) -> None:
        if stop_commands := self.metadata.get('stop_commands', []):
            for stop_command in stop_commands:
                formatted_command = self._format_command(self.platform.modules.shlex.split(stop_command))
                self._execute_lifecycle_command(
                    formatted_command,
                    f'Running stop command: {stop_command}',
                    'Stop command',
                    f'Unable to run stop command in Agent container `{self._container_name}`',
                )

        for command in (
            ['docker', 'stop', '-t', '0', self._container_name],
            # Remove manually rather than using the `--rm` flag of the `run` command to allow for
            # debugging issues that caused the Agent container to stop
            ['docker', 'rm', self._container_name],
        ):
            process = self._captured_process(command)
            if process.returncode:
                raise RuntimeError(
                    f'Unable to stop Agent container `{self._container_name}`: {process.stdout.decode("utf-8")}'
                )

    def restart(self) -> None:
        process = self._captured_process(['docker', 'restart', self._container_name])
        if process.returncode:
            raise RuntimeError(
                f'Unable to restart Agent container `{self._container_name}`: {process.stdout.decode("utf-8")}'
            )

    def invoke(self, args: list[str], *, env_vars: dict[str, str] | None = None) -> None:
        self.run_command(['agent', *args], env_vars=env_vars)

    def run_command(self, args: list[str], *, env_vars: dict[str, str] | None = None) -> None:
        self._run_command(self._format_command([*args], env_vars=env_vars), check=True)

    def enter_shell(self) -> None:
        self._run_command(self._format_command(['cmd' if self._is_windows_container else 'bash']), check=True)

    @stamina.retry(on=RuntimeError, attempts=3)
    def __pull_image(self, agent_build):
        process = self._run_command(['docker', 'pull', agent_build])
        if process.returncode:
            raise RuntimeError(f'Could not pull image {agent_build}')


def _apt_mirror_reset_script(
    *,
    mirrorlist_file: str = APT_MIRRORLIST_FILE,
    deb822_sources_file: str = APT_DEB822_SOURCES_FILE,
) -> str:
    return (
        f'if [ -f {mirrorlist_file} ]; then echo {APT_MIRROR} > {mirrorlist_file}; fi; '
        f'if [ -f {deb822_sources_file} ]; then '
        'sed -i -E '
        f"-e 's#^(URIs:[[:space:]]+).*ports\\.ubuntu\\.com.*$#\\1{APT_PORTS_MIRROR}#' "
        f"-e 's#^(URIs:[[:space:]]+).*(archive|security)\\.ubuntu\\.com.*$#\\1{APT_MIRROR}#' "
        f'{deb822_sources_file}; fi'
    )


@cache
def _get_hostname():
    import socket

    return socket.gethostname().lower()


def _find_free_cmd_port() -> int:
    """
    Pick a free port for the Agent's CMD API, outside the kernel's ephemeral port range.

    The Agent's other processes (process-agent, security-agent, Agent Data Plane) listen on random
    loopback ports and can start before the core Agent binds its CMD API. Since the Agent runs on
    the host network, a CMD port from the ephemeral range can be taken by one of them first, and the
    core Agent then exits with `address already in use`. Linux starts that range at 32768, and macOS
    and Windows at 49152.
    """
    import random
    import socket
    from contextlib import closing

    for port in random.sample(CMD_PORT_RANGE, CMD_PORT_ATTEMPTS):
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
            try:
                s.bind(('127.0.0.1', port))
            except OSError:
                continue

            return port

    raise RuntimeError(
        f'Unable to find a free port for the Agent CMD API between {CMD_PORT_RANGE.start} and {CMD_PORT_RANGE.stop - 1}'
    )
