# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
import subprocess
import sys

import pytest
import tenacity
from mock import mock

from datadog_checks.dev import EnvVars, environment_run
from datadog_checks.dev._env import (
    E2E_ENV_VAR_PREFIX,
    E2E_PARENT_PYTHON,
    E2E_PREFIX,
    E2E_SET_UP,
    E2E_TEAR_DOWN,
    set_up_env,
    tear_down_env,
)
from datadog_checks.dev.ci import running_on_ci


def test_set_up_env_default_true():
    with EnvVars(ignore=[E2E_SET_UP]):
        assert set_up_env() is True


def test_set_up_env_false():
    with EnvVars({E2E_SET_UP: 'false'}):
        assert set_up_env() is False


def test_tear_down_env_default_true():
    with EnvVars(ignore=[E2E_TEAR_DOWN]):
        assert tear_down_env() is True


def test_tear_down_env_false():
    with EnvVars({E2E_TEAR_DOWN: 'false'}):
        assert tear_down_env() is False


@pytest.mark.parametrize(
    "attempts,expected_call_count",
    [
        (None, 1),
        (0, 1),
        (1, 1),
        (3, 3),
    ],
)
def test_environment_run_on_failed_conditions(attempts, expected_call_count):
    up = mock.MagicMock()
    down = mock.MagicMock()
    condition = mock.MagicMock()
    condition.side_effect = Exception("exception")

    expected_exception = tenacity.RetryError
    if attempts is None:
        if running_on_ci():
            expected_call_count = 2
        else:
            expected_exception = Exception

    with pytest.raises(expected_exception):
        with environment_run(up=up, down=down, attempts=attempts, conditions=[condition]):
            pass

    assert condition.call_count == expected_call_count


def test_environment_run_condition_failed_only_on_first_run():
    up = mock.MagicMock()
    up.return_value = "{}"
    down = mock.MagicMock()
    condition = mock.MagicMock()
    condition.side_effect = [Exception("exception"), None, None]

    with environment_run(up=up, down=down, attempts=3, conditions=[condition]) as result:
        assert condition.call_count == 2
        assert result == "{}"


@pytest.mark.parametrize(
    'launch_env, expected',
    [
        # Regression test for AI-7376: a pytest retry started an E2E environment after `docker_run` saved state.
        pytest.param({}, False, id='ordinary-run'),
        pytest.param({E2E_TEAR_DOWN: 'false'}, True, id='env-start'),
        pytest.param({E2E_SET_UP: 'false'}, True, id='env-stop'),
        pytest.param({E2E_PARENT_PYTHON: sys.executable}, True, id='env-test'),
        pytest.param({f'{E2E_ENV_VAR_PREFIX}docker_volumes': 'W10='}, True, id='saved-state'),
    ],
)
def test_e2e_mode_comes_from_launch_environment(launch_env, expected):
    env = {key: value for key, value in os.environ.items() if not key.startswith(E2E_PREFIX)}
    env.update(launch_env)
    script = (
        'from datadog_checks.dev._env import e2e_active, save_state\n'
        "save_state('docker_compose_metadata', {'project_name': 'project'})\n"
        'print(e2e_active())\n'
    )

    output = subprocess.check_output([sys.executable, '-c', script], env=env, text=True)

    assert output.strip() == str(expected)


class SetUpError(Exception):
    pass


@pytest.mark.parametrize('failing_step', ['up', 'condition', 'fixture_body'])
def test_environment_run_tears_down_failed_setup_in_set_up_only_mode(failing_step):
    # A failed `ddev env start` must not leave a kind cluster or Compose project running that ddev has no record of
    up = mock.MagicMock(return_value=None, side_effect=SetUpError if failing_step == 'up' else None)
    down = mock.MagicMock()
    condition = mock.MagicMock(side_effect=SetUpError if failing_step == 'condition' else None)

    with EnvVars({E2E_TEAR_DOWN: 'false'}), mock.patch('datadog_checks.dev.env.running_on_ci', return_value=False):
        with pytest.raises(SetUpError):
            with environment_run(up=up, down=down, conditions=[condition]):
                if failing_step == 'fixture_body':
                    raise SetUpError

    down.assert_called_once_with()


def test_environment_run_keeps_successful_setup_in_set_up_only_mode():
    # `ddev env test` and `ddev env stop` rely on the environment still running after `ddev env start`
    down = mock.MagicMock()

    with EnvVars({E2E_TEAR_DOWN: 'false'}):
        with environment_run(up=mock.MagicMock(return_value=None), down=down):
            pass

    down.assert_not_called()


def test_environment_run_reports_cleanup_failure_on_setup_error():
    # The user must see both the setup error and that the environment may still be running
    down = mock.MagicMock(side_effect=RuntimeError('cleanup failed'))

    with EnvVars({E2E_TEAR_DOWN: 'false'}), mock.patch('datadog_checks.dev.env.running_on_ci', return_value=False):
        with pytest.raises(SetUpError) as exc_info:
            with environment_run(up=mock.MagicMock(side_effect=SetUpError), down=down):
                pass

    assert any('cleanup failed' in note for note in exc_info.value.__notes__)


def test_environment_run_tears_down_failed_setup_when_on_error_fails():
    # `docker_run` collects logs in `on_error`; a failed or interrupted log dump must not skip the cleanup
    down = mock.MagicMock()
    on_error = mock.MagicMock(side_effect=RuntimeError('logs failed'))

    with EnvVars({E2E_TEAR_DOWN: 'false'}), mock.patch('datadog_checks.dev.env.running_on_ci', return_value=False):
        with pytest.raises(RuntimeError):
            with environment_run(up=mock.MagicMock(side_effect=SetUpError), down=down, on_error=on_error):
                pass

    down.assert_called_once_with()


@pytest.mark.parametrize('tear_down', ['true', 'false'])
@pytest.mark.parametrize('attempts', [1, 3])
def test_environment_run_calls_on_error_before_final_teardown(tear_down, attempts):
    # `on_error` (such as `ComposeFileLogs`) must run while the last failed attempt's environment still exists
    events = []

    def up():
        events.append('up')
        raise SetUpError

    def down():
        events.append('down')

    def on_error(exc):
        events.append('on_error')

    with EnvVars({E2E_TEAR_DOWN: tear_down}):
        with pytest.raises(tenacity.RetryError):
            with environment_run(up=up, down=down, on_error=on_error, attempts=attempts, attempts_wait=0):
                pass

    expected = ['up', 'down'] * (attempts - 1) + ['up', 'on_error', 'down']
    assert events == expected
