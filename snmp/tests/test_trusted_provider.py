# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os
from typing import Any, Callable, Iterator  # noqa: F401

import pytest

from datadog_checks.base import ConfigurationError
from datadog_checks.dev import temp_dir
from datadog_checks.snmp import SnmpCheck

from . import common
from .utils import mkdir_p, mock_profiles_confd_default_root, mock_profiles_confd_user_root

pytestmark = [pytest.mark.unit, common.python_suite_only]

PROFILE = 'metrics: []\n'


@pytest.fixture
def ignore_untrusted_file_params(datadog_agent, monkeypatch):
    # type: (Any, Any) -> Callable[[list], None]
    monkeypatch.setitem(datadog_agent._config, 'integration_ignore_untrusted_file_params', True)
    monkeypatch.setitem(datadog_agent._config, 'integration_trusted_providers', ['file'])
    return lambda allowlist: monkeypatch.setitem(datadog_agent._config, 'integration_file_paths_allowlist', allowlist)


@pytest.fixture
def layout():
    # type: () -> Iterator[dict]
    """Agent-managed profile directories plus files outside them."""
    with temp_dir() as tmp:
        user_root = os.path.join(tmp, 'conf.d', 'snmp.d', 'profiles')
        default_root = os.path.join(tmp, 'conf.d', 'snmp.d', 'default_profiles')
        outside = os.path.join(tmp, 'outside')
        for directory in (user_root, default_root, os.path.join(outside, 'mibs')):
            mkdir_p(directory)
        for path in (os.path.join(user_root, 'managed.yaml'), os.path.join(outside, 'custom.yaml')):
            with open(path, 'w') as f:
                f.write(PROFILE)
        os.symlink(os.path.join(outside, 'custom.yaml'), os.path.join(user_root, 'link.yaml'))
        with mock_profiles_confd_user_root(user_root), mock_profiles_confd_default_root(default_root):
            yield {'user_root': user_root, 'outside': outside}


def build_from_provider(init_config, provider):
    # type: (dict, str) -> Any
    check = SnmpCheck('snmp', init_config, [common.generate_instance_config(common.SUPPORTED_METRIC_TYPES)])
    # The Agent sets the provider after construction, so validation must not run in __init__.
    check.provider = provider
    return check._config


# Each builder receives the directory outside the Agent-managed profile directories.
UNTRUSTED_FILES = pytest.mark.parametrize(
    'build_init_config, option',
    [
        pytest.param(lambda out: {'mibs_folder': os.path.join(out, 'mibs')}, 'mibs_folder', id='mibs_folder'),
        pytest.param(
            lambda out: {'profiles': {'p': {'definition_file': os.path.join(out, 'custom.yaml')}}},
            'definition_file',
            id='absolute',
        ),
        # Resolved under the user profile root, then leaves it.
        pytest.param(
            lambda out: {'profiles': {'p': {'definition_file': '../../../outside/custom.yaml'}}},
            'definition_file',
            id='traversal',
        ),
        # The link sits in a managed directory, but its target does not.
        pytest.param(
            lambda out: {'profiles': {'p': {'definition_file': 'link.yaml'}}}, 'definition_file', id='symlink'
        ),
        pytest.param(
            lambda out: {'profiles': {'p': {'definition': {'extends': [os.path.join(out, 'custom.yaml')]}}}},
            'extends',
            id='inline extends',
        ),
        # The loader iterates `extends` as is, so a mapping's keys are read as files too.
        pytest.param(
            lambda out: {'profiles': {'p': {'definition': {'extends': {os.path.join(out, 'custom.yaml'): None}}}}},
            'extends',
            id='inline extends mapping',
        ),
    ],
)


@UNTRUSTED_FILES
def test_untrusted_file_blocked_from_untrusted_provider(
    ignore_untrusted_file_params, layout, build_init_config, option
):
    ignore_untrusted_file_params([])
    with pytest.raises(ConfigurationError, match="^Field '{}' is not allowed from untrusted provider".format(option)):
        build_from_provider(build_init_config(layout['outside']), 'kubernetes')


@UNTRUSTED_FILES
def test_untrusted_file_allowed_via_allowlist(ignore_untrusted_file_params, layout, build_init_config, option):
    ignore_untrusted_file_params([layout['outside']])
    build_from_provider(build_init_config(layout['outside']), 'kubernetes')


@UNTRUSTED_FILES
def test_untrusted_file_allowed_from_trusted_provider(ignore_untrusted_file_params, layout, build_init_config, option):
    ignore_untrusted_file_params([])
    build_from_provider(build_init_config(layout['outside']), 'file')


def test_managed_profile_file_not_validated(ignore_untrusted_file_params, layout):
    ignore_untrusted_file_params([])
    build_from_provider({'profiles': {'p': {'definition_file': 'managed.yaml'}}}, 'kubernetes')


def test_malformed_extends_skips_only_that_profile(ignore_untrusted_file_params, layout):
    """A non-string `extends` entry names no file, so the loader skips that profile instead of the check failing."""
    ignore_untrusted_file_params([])
    init_config = {
        'profiles': {
            'broken': {'definition': {'extends': [None]}},
            'good': {'definition_file': 'managed.yaml'},
        }
    }
    check = SnmpCheck('snmp', init_config, [common.generate_instance_config(common.SUPPORTED_METRIC_TYPES)])
    check.provider = 'file'
    assert set(check.profiles) == {'good'}


def test_refused_base_profile_leaves_inline_definition_unchanged(ignore_untrusted_file_params, layout):
    """Loading retries on every run until fixed, so a refused base must not leave earlier bases merged in."""
    ignore_untrusted_file_params([])
    with open(os.path.join(layout['user_root'], 'base.yaml'), 'w') as f:
        f.write('metrics: [{OID: 1.3.6.1.2.1.1.3.0, name: sysUpTime}]\n')
    definition = {'extends': ['base.yaml', os.path.join(layout['outside'], 'custom.yaml')]}
    init_config = {'profiles': {'p': {'definition': definition}}}
    check = SnmpCheck('snmp', init_config, [common.generate_instance_config(common.SUPPORTED_METRIC_TYPES)])
    check.provider = 'kubernetes'
    for _ in range(2):
        with pytest.raises(ConfigurationError, match="^Field 'extends' is not allowed from untrusted provider"):
            _ = check.profiles
    assert definition == {'extends': ['base.yaml', os.path.join(layout['outside'], 'custom.yaml')]}


@pytest.mark.parametrize(
    'profile',
    [
        pytest.param({'definition_file': 'managed_extends.yaml'}, id='managed definition_file'),
        pytest.param({'definition': {'extends': ['managed_extends.yaml']}}, id='inline extends of a managed file'),
    ],
)
def test_references_inside_managed_file_not_validated(ignore_untrusted_file_params, layout, profile):
    """A managed file's own `extends` were written by its administrator, not chosen by the configuration."""
    ignore_untrusted_file_params([])
    with open(os.path.join(layout['user_root'], 'managed_extends.yaml'), 'w') as f:
        f.write('extends: [{}]\n'.format(os.path.join(layout['outside'], 'custom.yaml')))
    build_from_provider({'profiles': {'p': profile}}, 'kubernetes')


def test_references_inside_unmanaged_file_still_validated(ignore_untrusted_file_params, layout):
    allowed_dir = os.path.join(layout['outside'], 'allowed')
    mkdir_p(allowed_dir)
    allowed_file = os.path.join(allowed_dir, 'allowed.yaml')
    with open(allowed_file, 'w') as f:
        f.write('extends: [{}]\n'.format(os.path.join(layout['outside'], 'custom.yaml')))
    ignore_untrusted_file_params([allowed_dir])
    with pytest.raises(ConfigurationError, match="^Field 'extends' is not allowed from untrusted provider"):
        build_from_provider({'profiles': {'p': {'definition_file': allowed_file}}}, 'kubernetes')
