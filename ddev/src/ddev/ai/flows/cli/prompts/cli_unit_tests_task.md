---
type: prompt
name: cli_unit_tests_task
---
Write and run the unit tests for **${integration}**.

You wrote the code under test earlier in this conversation: test it with what you know of why it
works the way it does. These tests run offline on the captures; do not use `docker` or the
`ddev_env_*` tools.

Every test must be justified by the code as it stands: before adding one, state to yourself the bug
it would catch. Test behavior at each unit's boundary, parametrize variants of the same behavior,
and do not test language or framework mechanics (a constructor storing its arguments, a constant
having its declared value). Mark every unit test module with `pytestmark = pytest.mark.unit`.

- **Capture loader**: one helper in `tests/helpers.py` returns a capture's stdout, stderr, and exit
  code from its `.txt`, `.stderr`, and `.meta.json` files, decoding exactly as the runner does.
- **Parsers** (`tests/test_parsers.py`): parse every `.txt` in `tests/fixtures/captured/` and assert
  concrete values read from it, not only that parsing succeeds. Error captures drive the error
  paths. Cover a changed shape with labelled synthetic input.
- **Runner**: exercise the real runner with tiny real processes started from `sys.executable` (an
  exit code, output on stderr, a sleep longer than the timeout) and a path that does not exist, so
  the test proves the result tells timeout, missing binary, and error exit apart.
- **Check** (`tests/test_unit.py`): run the real check with `dd_run_check`, replacing the runner at
  its import location with a strict stub from `tests/helpers.py`. The stub maps each argv the check
  is expected to build to a capture, checks that the argv's words after the program match the
  capture's `.meta.json` argv, and fails the test on any other argv, so a new or changed command cannot
  escape coverage. Assert metric values, types, and tags, the availability metric, version metadata,
  warnings, and fatal raises. Cover each designed failure: timeout, missing binary, error exit,
  unparseable output, an optional command failing while the others still report, and the effect of
  each option, including the argv with `sudo` on and off.
- **Metadata**: in the success case, assert
  `aggregator.assert_metrics_using_metadata(get_metadata_metrics(), check_submission_type=True)`
  and `aggregator.assert_all_metrics_covered()`. The check runs in-process, so the aggregator holds
  submission types, which `check_submission_type=True` maps to the backend types in metadata.

Run `ddev_lint` with fmt=true, then `ddev_test` with pytest_args
`["-m", "unit", "--cov=datadog_checks.<package>", "--cov-report=term-missing"]`. Cover every line
that carries behavior; justify any uncovered line in the summary. Repair code defects the tests
reveal, then rerun. Finish with `ddev_lint` without formatting.

Finish with a concise reviewer summary: test files, the exact commands with their pass counts and
coverage, repairs to production code and why, synthetic inputs and why no capture covers them, and
remaining gaps.
