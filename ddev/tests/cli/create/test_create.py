# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Behaviour-level tests for the `ddev create` command group."""

from __future__ import annotations

import json

import httpx
import pytest

from ddev.cli.create._base_version import BASE_CHANGELOG_URL, PYPI_URL

from .helpers import AGENT_BASE_VERSION, PYPI_BASE_VERSION


@pytest.mark.parametrize(
    'subcommand',
    ['check', 'jmx', 'logs', 'event', 'metrics-crawler'],
)
def test_default_create_writes_manifest_without_overrides(ddev, empty_repo, subcommand):
    result = ddev('create', subcommand, 'my_integration')
    assert result.exit_code == 0, result.output

    integration_dir = empty_repo.path / 'my_integration'
    assert integration_dir.is_dir()
    manifest_path = integration_dir / 'manifest.json'
    assert manifest_path.is_file()
    json.loads(manifest_path.read_text())
    assert not (empty_repo.path / '.ddev' / 'config.toml').exists()


@pytest.mark.parametrize(
    'subcommand',
    ['check', 'jmx', 'logs', 'event', 'metrics-crawler'],
)
def test_default_create_includes_owner_placeholder(ddev, empty_repo, subcommand):
    """Every generated manifest must include an owner key, matching every shipped manifest."""
    result = ddev('create', subcommand, 'my_integration')
    assert result.exit_code == 0, result.output

    manifest_path = empty_repo.path / 'my_integration' / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    assert manifest['owner'] == '<FILL IN>'


@pytest.mark.parametrize(
    'subcommand',
    ['check', 'jmx', 'logs', 'event', 'metrics-crawler'],
)
def test_skip_manifest_does_not_affect_new_integration_scaffolding(ddev, empty_repo, subcommand):
    result = ddev('create', subcommand, 'my_integration', '--skip-manifest')
    assert result.exit_code == 0, result.output

    integration_dir = empty_repo.path / 'my_integration'
    assert integration_dir.is_dir()
    manifest_path = integration_dir / 'manifest.json'
    assert manifest_path.is_file()
    json.loads(manifest_path.read_text())
    assert not (empty_repo.path / '.ddev' / 'config.toml').exists()
    assert 'deprecated' not in result.output.lower()


@pytest.mark.parametrize('dropped', ['tile', 'snmp_tile', 'marketplace'])
def test_all_dropped_types_abort(ddev, empty_repo, dropped):
    result = ddev('create', 'foo', '--type', dropped, '--dry-run')
    assert result.exit_code != 0


def test_type_shim_dispatches_to_subcommand(ddev, empty_repo):
    result = ddev(
        'create',
        'my_integration',
        '--type',
        'check',
        '--dry-run',
    )
    assert result.exit_code == 0, result.output
    assert '--type=check` is deprecated' in result.output
    assert 'Will create' in result.output


def test_dry_run_does_not_write_anything(ddev, empty_repo):
    result = ddev('create', 'check', 'my_integration', '--dry-run')
    assert result.exit_code == 0, result.output
    assert not (empty_repo.path / 'my_integration').exists()
    assert not (empty_repo.path / '.ddev' / 'config.toml').exists()


def test_datadog_prefix_rejected(ddev, empty_repo):
    result = ddev('create', 'check', 'datadog_thing')
    assert result.exit_code != 0
    assert 'cannot start with' in result.output


@pytest.mark.parametrize('bad_name', ['_my_thing', 'my_thing_', 'foo-', '.bar', 'baz.', 'a@b', 'a/b'])
def test_invalid_integration_name_aborts(ddev, empty_repo, bad_name):
    """Names with leading/trailing non-alphanumerics or disallowed characters abort before any scaffolding.

    Names starting with a dash are blocked earlier by click's option parser; this test covers the
    full surface our own validator owns.
    """
    result = ddev('create', 'check', bad_name)
    assert result.exit_code != 0
    assert 'Invalid integration name' in result.output
    assert bad_name in result.output


def test_existing_directory_aborts(ddev, empty_repo):
    (empty_repo.path / 'my_integration').mkdir()
    result = ddev('create', 'check', 'my_integration')
    assert result.exit_code != 0
    assert 'already exists' in result.output


def test_help_lists_subcommands(ddev):
    result = ddev('create', '--help')
    assert result.exit_code == 0
    for sub in ('check', 'check-only', 'jmx', 'logs', 'event', 'metrics-crawler'):
        assert sub in result.output


def test_check_only_requires_existing_manifest(ddev, empty_repo):
    result = ddev('create', 'check-only', 'partner_thing')
    assert result.exit_code != 0
    assert 'manifest.json' in result.output


def test_check_only_skip_manifest_scaffolds_without_existing_manifest(ddev, empty_repo):
    result = ddev('create', 'check-only', 'partner_thing', '--skip-manifest')
    assert result.exit_code == 0, result.output

    integration_dir = empty_repo.path / 'partner_thing'
    assert (integration_dir / 'datadog_checks' / 'partner_thing' / '__about__.py').is_file()
    assert not (integration_dir / 'manifest.json').exists()


def _write_partner_manifest(integration_dir):
    integration_dir.mkdir()
    (integration_dir / 'manifest.json').write_text(
        json.dumps(
            {
                'author': {
                    'name': 'Partner',
                    'support_email': 'support@partner.com',
                    'homepage': 'https://partner.com',
                    'sales_email': 'sales@partner.com',
                }
            }
        )
    )


def test_check_only_with_prefilled_manifest(ddev, empty_repo):
    _write_partner_manifest(empty_repo.path / 'partner_thing')
    result = ddev('create', 'check-only', 'partner_thing')
    assert result.exit_code == 0, result.output


def test_check_only_writes_into_existing_author_prefixed_directory(ddev, empty_repo):
    """`check_only` scaffolded files land in the directory that holds the existing manifest."""
    integration_dir = empty_repo.path / 'partner_thing'
    _write_partner_manifest(integration_dir)

    result = ddev('create', 'check-only', 'partner_thing')
    assert result.exit_code == 0, result.output

    # Files must land in the manifest's directory, not a sibling stripped-name directory.
    assert (integration_dir / 'pyproject.toml').is_file()
    assert (integration_dir / 'datadog_checks' / 'partner_thing' / '__about__.py').is_file()
    assert not (empty_repo.path / 'thing').exists()


def test_check_only_hyphenated_author_does_not_double_segment(ddev, empty_repo):
    """A hyphenated author (e.g. `My-Partner`) must match the underscored directory and strip cleanly."""
    integration_dir = empty_repo.path / 'my_partner_thing'
    integration_dir.mkdir()
    (integration_dir / 'manifest.json').write_text(
        json.dumps(
            {
                'author': {
                    'name': 'My-Partner',
                    'support_email': 'support@my-partner.com',
                    'homepage': 'https://my-partner.com',
                    'sales_email': 'sales@my-partner.com',
                }
            }
        )
    )

    result = ddev('create', 'check-only', 'my_partner_thing')
    assert result.exit_code == 0, result.output

    # The package path must be `my_partner_thing`, NOT `my_partner_my_partner_thing`.
    assert (integration_dir / 'datadog_checks' / 'my_partner_thing' / '__about__.py').is_file()
    assert not (integration_dir / 'datadog_checks' / 'my_partner_my_partner_thing').exists()


def test_bare_positional_aborts_with_subcommand_hint(ddev, empty_repo):
    """A bare-positional `ddev create NAME` points the user at the new subcommand surface."""
    result = ddev('create', 'ACME')
    assert result.exit_code != 0
    # The error must mention at least one of the new subcommands so users have something to copy.
    output = result.output.lower()
    assert 'ddev create check' in output or 'ddev create logs' in output
    assert 'acme' in output.lower()


def test_location_flag_writes_outside_repo(ddev, empty_repo, tmp_path):
    """`--location <path>` scaffolds into <path>/NAME/ instead of <repo>/NAME/."""
    target = tmp_path / 'outside_repo'
    target.mkdir()

    result = ddev(
        'create',
        'check',
        'my_integration',
        '--location',
        str(target),
    )
    assert result.exit_code == 0, result.output
    assert (target / 'my_integration' / 'pyproject.toml').is_file()
    assert not (empty_repo.path / 'my_integration').exists()


def test_location_flag_accepts_relative_path(ddev, empty_repo, tmp_path, monkeypatch):
    """`--location` accepts a relative path and resolves it against the current working directory."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'relative_target').mkdir()

    result = ddev(
        'create',
        'check',
        'my_integration',
        '--location',
        'relative_target',
    )
    assert result.exit_code == 0, result.output
    assert (tmp_path / 'relative_target' / 'my_integration' / 'pyproject.toml').is_file()


def test_type_flag_without_value_aborts_with_targeted_message(ddev, empty_repo):
    """`ddev create NAME --type` (no value) must name the missing value, not the generic 'use a subcommand' message."""
    result = ddev('create', 'my_integration', '--type')
    assert result.exit_code != 0
    assert '--type' in result.output
    assert 'requires a value' in result.output


def test_type_flag_empty_after_equals_aborts_with_targeted_message(ddev, empty_repo):
    """`ddev create NAME --type=` (empty value after the equals) is a missing value, not the type name ``."""
    result = ddev('create', 'my_integration', '--type=')
    assert result.exit_code != 0
    assert '--type' in result.output
    assert 'requires a value' in result.output
    assert 'Unknown integration type' not in result.output


@pytest.mark.parametrize(
    'type_args',
    [
        pytest.param(['--type', 'jmx'], id='long-space'),
        pytest.param(['--type=jmx'], id='long-equals'),
        pytest.param(['-t', 'jmx'], id='short-space'),
    ],
)
def test_type_shim_accepts_legacy_prefix_position(ddev, empty_repo, type_args):
    """The legacy `ddev create --type jmx NAME` form (flag before the name) still dispatches.

    The shim resolves `--type` inside the group's command resolution, which click only reaches
    if its option parser does not reject the unknown flag first; this covers the flag appearing
    before the positional name, the form the pre-migration docs used.
    """
    result = ddev(
        'create',
        *type_args,
        'my_integration',
        '--dry-run',
    )
    assert result.exit_code == 0, result.output
    assert 'deprecated' in result.output
    assert 'No such option' not in result.output


def test_type_shim_prefix_position_aborts_for_dropped_type(ddev, empty_repo):
    """A dropped type in the legacy prefix position still aborts."""
    result = ddev('create', '--type', 'tile', 'my_integration')
    assert result.exit_code != 0
    assert 'no longer supported' in result.output
    assert 'No such option' not in result.output


def test_global_quiet_suppresses_tree_and_keeps_headline(ddev, empty_repo):
    """`ddev -q create ...` suppresses the file-tree printout but still emits the one-line `Created` headline."""
    result = ddev('-q', 'create', 'check', 'my_integration')
    assert result.exit_code == 0, result.output
    assert 'my_integration' in result.output
    # The full tree must NOT appear in quiet mode.
    assert '└──' not in result.output and '├──' not in result.output


def test_dry_run_tree_uses_pipe_middle_for_non_last_directory(ddev, empty_repo):
    """Non-last directories at depth >= 2 in the dry-run tree use `├──`, not `└──`."""
    result = ddev('create', 'check', 'my_integration', '--dry-run')
    assert result.exit_code == 0, result.output
    # The `assets/` subtree has both `configuration/` and `dashboards/`; the non-last
    # of the two must use the middle connector. Prior bug always rendered `└──`.
    assert '├── configuration' in result.output or '├── dashboards' in result.output


def test_jmx_template_defaults_take_no_arguments(ddev, empty_repo, tmp_path):
    """The scaffolded JMX `defaults.py` defines zero-argument functions.

    `instance.py` invokes them as `getattr(defaults, ...)()` with no arguments; a `(field, value)`
    signature would crash every JMX-scaffolded integration at runtime with `TypeError`.
    """
    import importlib.util
    import inspect

    result = ddev('create', 'jmx', 'smoke_jmx')
    assert result.exit_code == 0, result.output

    defaults_path = empty_repo.path / 'smoke_jmx' / 'datadog_checks' / 'smoke_jmx' / 'config_models' / 'defaults.py'
    assert defaults_path.is_file(), defaults_path

    spec = importlib.util.spec_from_file_location('smoke_jmx_defaults', str(defaults_path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    public_callables = [
        getattr(module, name) for name in dir(module) if not name.startswith('_') and callable(getattr(module, name))
    ]
    assert public_callables, 'defaults.py exposed no callables'
    for fn in public_callables:
        sig = inspect.signature(fn)
        assert len(sig.parameters) == 0, f'{fn.__name__}{sig} should take no arguments'
        fn()  # raises TypeError if it doesn't


def test_type_flag_consumes_flag_shaped_value_as_missing(ddev, empty_repo):
    """A flag-shaped token following `--type` is treated as a missing value, not parsed as the type."""
    result = ddev('create', 'my_integration', '--type', '--dry-run')
    assert result.exit_code != 0
    # The targeted "requires a value" message must fire, not the generic "Unknown integration type".
    assert 'requires a value' in result.output
    assert 'Unknown integration type' not in result.output


def test_check_only_non_object_manifest_aborts(ddev, empty_repo):
    """A `manifest.json` whose top-level JSON is not an object aborts with a clear message."""
    integration_dir = empty_repo.path / 'partner_thing'
    integration_dir.mkdir()
    (integration_dir / 'manifest.json').write_text('["not", "an", "object"]')

    result = ddev('create', 'check-only', 'partner_thing')
    assert result.exit_code != 0
    assert 'does not contain a JSON object' in result.output


@pytest.mark.parametrize(
    'json_author_name',
    [
        '""',  # empty
        '"   "',  # whitespace-only
        '"!@#$"',  # all-symbol -> normalize_display_name collapses to ""
        '"   !!!  "',  # whitespace + all-symbol
    ],
)
def test_check_only_rejects_unusable_author_name(ddev, empty_repo, json_author_name):
    """Author names that normalize to an empty value abort before any path computation."""
    integration_dir = empty_repo.path / 'partner_thing'
    integration_dir.mkdir()
    (integration_dir / 'manifest.json').write_text(f'{{"author": {{"name": {json_author_name}}}}}')

    result = ddev('create', 'check-only', 'partner_thing')
    assert result.exit_code != 0
    assert 'Unable to determine author from manifest' in result.output
    # No scaffolded files must have escaped to the filesystem root or anywhere outside the integration.
    assert not (integration_dir / 'pyproject.toml').exists()


def test_check_only_partial_write_failure_does_not_recommend_deleting_directory(ddev, empty_repo, fail_on_second_write):
    """`check_only` partial-write errors list scaffolded files instead of recommending directory deletion."""
    integration_dir = empty_repo.path / 'partner_thing'
    integration_dir.mkdir()
    (integration_dir / 'manifest.json').write_text(
        json.dumps({'author': {'name': 'Partner', 'support_email': 'p@p.com'}})
    )

    result = ddev('create', 'check-only', 'partner_thing')
    assert result.exit_code != 0
    # The message must NOT tell the user to remove the directory (it holds their manifest).
    assert 'Remove `' not in result.output or str(integration_dir) not in result.output
    # The message MUST point at the scaffolded files specifically.
    assert 'scaffolded files' in result.output or 'No files were written' in result.output


def test_non_check_only_partial_write_failure_recommends_deleting_directory(ddev, empty_repo, fail_on_second_write):
    """For `check` (and other types where the dir was freshly created), the message stays directory-scoped."""
    result = ddev('create', 'check', 'my_integration')
    assert result.exit_code != 0
    assert 'Remove `' in result.output
    assert 'my_integration' in result.output


@pytest.mark.parametrize('subcommand', ['check', 'jmx', 'logs'])
def test_core_templates_require_latest_base_on_pypi(ddev, empty_repo, subcommand):
    result = ddev('create', subcommand, 'my_integration')
    assert result.exit_code == 0, result.output

    pyproject = (empty_repo.path / 'my_integration' / 'pyproject.toml').read_text()
    assert f'"datadog-checks-base>={PYPI_BASE_VERSION}"' in pyproject


def test_create_aborts_without_writing_when_base_version_is_unknown(ddev, empty_repo, base_version_responses):
    base_version_responses[PYPI_URL] = httpx.ConnectError('down')
    base_version_responses[BASE_CHANGELOG_URL] = httpx.ConnectError('down')

    result = ddev('create', 'check', 'my_integration')
    assert result.exit_code == 1, result.output
    assert 'datadog-checks-base' in result.output
    assert not (empty_repo.path / 'my_integration').exists()


@pytest.mark.parametrize(
    'args',
    [
        pytest.param(['check', 'my_integration', '--dry-run'], id='dry-run'),
        pytest.param(['event', 'my_integration'], id='event'),
        pytest.param(['metrics-crawler', 'my_integration'], id='metrics-crawler'),
    ],
)
def test_create_skips_base_version_lookup_when_unused(ddev, empty_repo, base_version_responses, args):
    base_version_responses[PYPI_URL] = AssertionError('the base version must not be looked up')
    base_version_responses[BASE_CHANGELOG_URL] = AssertionError('the base version must not be looked up')

    result = ddev('create', *args)
    assert result.exit_code == 0, result.output


def test_location_outside_core_requires_latest_agent_shipped_base(ddev, empty_repo, tmp_path):
    target = tmp_path / 'marketplace'
    target.mkdir()

    result = ddev('create', 'check', 'my_integration', '--location', str(target))
    assert result.exit_code == 0, result.output

    pyproject = (target / 'my_integration' / 'pyproject.toml').read_text()
    assert f'"datadog-checks-base>={AGENT_BASE_VERSION}"' in pyproject
