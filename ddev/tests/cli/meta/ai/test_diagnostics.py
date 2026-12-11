# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import pytest

from ddev.ai.agent.provider import ModelAccessCheck
from ddev.cli.meta.ai.tui.app import TogoApp


@pytest.mark.parametrize(
    ('args', 'exit_code', 'expected'),
    [
        (('models', 'list'), 0, 'claude-sonnet-5'),
        (('models', 'refresh'), 1, 'Live model discovery is only available on the AI Gateway route.'),
        (('auth', 'check', '--model', 'sonnet'), 1, 'No direct credential is configured'),
    ],
)
def test_diagnostics_report_results_without_opening_tui(ddev, mocker, args, exit_code, expected):
    launch = mocker.patch.object(TogoApp, 'run')
    result = ddev('meta', 'ai', 'togo', *args, catch_exceptions=True)

    assert result.exit_code == exit_code, result.output
    assert expected in result.output
    launch.assert_not_called()


@pytest.mark.parametrize('command', ['list', 'refresh'])
def test_catalog_commands_report_invalid_ai_config(ddev, config_file, command):
    config_file.model.ai.use_ai_gateway = 'invalid'
    config_file.save()

    result = ddev('meta', 'ai', 'togo', 'models', command)

    assert result.exit_code == 1, result.output
    assert 'use_ai_gateway' in result.output
    assert 'must be a boolean' in result.output


@pytest.mark.parametrize(
    ('key', 'confirmed'),
    [('test-key', True), ('test-key', False), (None, False)],
    ids=['direct-fallback', 'unconfirmed-fallback', 'no-fallback'],
)
def test_auth_check_flow_reports_direct_fallback_without_claiming_gateway_access(
    ddev, config_file, mocker, key, confirmed
):
    config_file.model.ai.use_ai_gateway = True
    if key is not None:
        config_file.model.ai.anthropic_api_key = key
    config_file.save()
    mocker.patch('ddev.utils.dd_auth.find_dd_auth', return_value=None)
    probe = mocker.patch(
        'ddev.ai.runtime.preflight.RunPreflight.check_access',
        side_effect=lambda agent: ModelAccessCheck(200, agent.model, confirmed),
    )

    result = ddev('meta', 'ai', 'togo', 'auth', 'check', '--flow', 'openmetrics', catch_exceptions=True)

    assert 'dd-auth was not found on PATH.' in result.output
    if key is None:
        assert result.exit_code == 1, result.output
        assert 'Direct fallback unavailable' in result.output
        probe.assert_not_awaited()
    else:
        assert 'Requested route: ai-gateway; effective route: direct.' in result.output
        assert 'AI Gateway access was not checked.' in result.output
        assert 'metrics_renamer: claude-opus-5-5 via opus, HTTP 200' in result.output
        assert 'integration_coder: claude-sonnet-5 via sonnet, HTTP 200' in result.output
        if confirmed:
            assert result.exit_code == 0, result.output
            assert 'Direct fallback access check passed for the selected models.' in result.output
        else:
            assert result.exit_code == 1, result.output
            assert 'response model not confirmed' in result.output
            assert 'Access could not be confirmed for every selected model.' in result.output
