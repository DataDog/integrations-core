# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import mock
import pytest
from packaging.version import Version

from datadog_checks.varnish import Varnish

from . import common, mocks

pyestmark = [pytest.mark.unit]


@mock.patch('datadog_checks.varnish.varnish.geteuid')
@mock.patch('datadog_checks.varnish.varnish.Varnish._get_version_info')
@mock.patch('datadog_checks.varnish.varnish.get_subprocess_output', side_effect=mocks.backend_manual_unhealthy_mock)
@pytest.mark.parametrize(
    'version, uuid, expected_cmd',
    [
        ((Version('4.0.0'), 'xml'), 0, [common.VARNISHADM_PATH, '-S', common.SECRETFILE_PATH, 'debug.health']),
        (
            (Version('4.1.0'), 'xml'),
            1,
            [
                'sudo',
                common.VARNISHADM_PATH,
                '-T',
                common.DAEMON_ADDRESS,
                '-S',
                common.SECRETFILE_PATH,
                'backend.list',
                '-p',
            ],
        ),
    ],
)
def test_command_line_manually_unhealthy(
    mock_subprocess, mock_version, mock_geteuid, aggregator, instance, version, uuid, expected_cmd
):
    """
    Test the varnishadm output with manually set health
    """
    instance['varnishadm'] = common.VARNISHADM_PATH
    instance['secretfile'] = common.SECRETFILE_PATH
    check = Varnish(common.CHECK_NAME, {}, [instance])

    mock_version.return_value = version
    mock_geteuid.return_value = uuid
    check.check(instance)

    args, _ = mock_subprocess.call_args
    assert args[0] == expected_cmd
    aggregator.assert_service_check(
        "varnish.backend_healthy", status=check.CRITICAL, tags=['backend:default', 'varnish_cluster:webs'], count=1
    )


@mock.patch('datadog_checks.varnish.varnish.geteuid')
@mock.patch('datadog_checks.varnish.varnish.Varnish._get_version_info')
@pytest.mark.parametrize(
    'version, uuid, expected_cmd, output_mock',
    [
        (
            (Version("3.9.0"), 'xml'),
            0,
            [common.VARNISHADM_PATH, '-S', common.SECRETFILE_PATH, 'debug.health'],
            mocks.debug_health_mock,
        ),
        (
            (Version('4.0.0'), 'xml'),
            0,
            [common.VARNISHADM_PATH, '-S', common.SECRETFILE_PATH, 'debug.health'],
            mocks.backend_list_mock_v4,
        ),
        (
            (Version('4.1.0'), 'xml'),
            1,
            [
                'sudo',
                common.VARNISHADM_PATH,
                '-T',
                common.DAEMON_ADDRESS,
                '-S',
                common.SECRETFILE_PATH,
                'backend.list',
                '-p',
            ],
            mocks.backend_list_mock_v4,
        ),
        (
            (Version('5.0.0'), 'json'),
            0,
            [
                common.VARNISHADM_PATH,
                '-T',
                common.DAEMON_ADDRESS,
                '-S',
                common.SECRETFILE_PATH,
                'backend.list',
                '-p',
            ],
            mocks.backend_list_mock_v5,
        ),
        (
            (Version('5.0.0'), 'json'),
            1,
            [
                'sudo',
                common.VARNISHADM_PATH,
                '-T',
                common.DAEMON_ADDRESS,
                '-S',
                common.SECRETFILE_PATH,
                'backend.list',
                '-p',
            ],
            mocks.backend_list_mock_v5,
        ),
        (
            (Version('6.5.0'), 'json'),
            0,
            [
                common.VARNISHADM_PATH,
                '-T',
                common.DAEMON_ADDRESS,
                '-S',
                common.SECRETFILE_PATH,
                'backend.list',
                '-p',
            ],
            mocks.backend_list_mock_v6_5,
        ),
        (
            (Version('6.5.0'), 'json'),
            1,
            [
                'sudo',
                common.VARNISHADM_PATH,
                '-T',
                common.DAEMON_ADDRESS,
                '-S',
                common.SECRETFILE_PATH,
                'backend.list',
                '-p',
            ],
            mocks.backend_list_mock_v6_5,
        ),
    ],
)
def test_command_line_healthy(
    mock_version, mock_geteuid, aggregator, instance, version, uuid, expected_cmd, output_mock
):
    """
    Test the Varnishadm output for version >= 4.x
    """
    instance['varnishadm'] = common.VARNISHADM_PATH
    instance['secretfile'] = common.SECRETFILE_PATH
    check = Varnish(common.CHECK_NAME, {}, [instance])

    mock_version.return_value = version
    mock_geteuid.return_value = uuid

    with mock.patch('datadog_checks.varnish.varnish.get_subprocess_output', side_effect=output_mock) as mock_subprocess:
        check.check(instance)
        args, _ = mock_subprocess.call_args
        assert args[0] == expected_cmd
    aggregator.assert_service_check(
        "varnish.backend_healthy", status=check.OK, tags=['backend:backend2', 'varnish_cluster:webs'], count=1
    )


@pytest.mark.parametrize(
    'provider, refused',
    [pytest.param('file', False, id='trusted provider'), pytest.param('kubernetes', True, id='untrusted provider')],
)
def test_command_field_provider_is_judged_under_process_isolation(
    dd_run_check, datadog_agent, monkeypatch, provider, refused
):
    """The isolated process judges the provider the Agent assigned, so only an untrusted one is refused."""
    # The Agent's defaults: the trusted-provider gate is off and only file and remote-config are trusted.
    # Set through monkeypatch, because the stub only resets for tests that request it.
    agent_defaults = {
        'integration_ignore_untrusted_file_params': False,
        'integration_trusted_providers': ['file', 'remote-config'],
        'integration_file_paths_allowlist': [],
        'integration_security_excluded_checks': [],
    }
    for key, value in agent_defaults.items():
        monkeypatch.setitem(datadog_agent._config, key, value)
    # `name` is set because Varnish replaces `self.name` with it, which the isolated process needs.
    instance = {'varnishstat': '/nonexistent/varnishstat', 'name': 'default', 'process_isolation': True}
    check = Varnish('varnish', {}, [instance])
    check.check_id = 'varnish:123'
    check.provider = provider

    # The binary does not exist, so a run that gets past the configuration fails when it executes it.
    with pytest.raises(Exception) as error:
        dd_run_check(check)

    assert ('untrusted provider' in str(error.value)) is refused
