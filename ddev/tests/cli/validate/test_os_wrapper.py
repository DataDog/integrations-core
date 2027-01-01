# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Tests for the OS wrapper erosion guard.

Without this validation, a new PR can reintroduce a raw `open()`/`subprocess`
call, or reach for the unenforcing module-level singleton inside a check class,
and every other test still passes while enforcement silently does nothing there.
"""

from __future__ import annotations

import pytest

from tests.helpers.api import write_file

COMPLIANT = """\
from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        with self.os.open(self.instance['path']) as f:
            f.read()
        self.os.run(['ls'], capture_output=True)
"""


RAW_OPEN = """\
from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        with open(self.instance['path']) as f:
            f.read()
"""


RAW_SUBPROCESS = """\
import subprocess

from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        subprocess.run(['ls'], capture_output=True)
"""


SINGLETON_IN_CHECK_CLASS = """\
from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.os_wrapper import unchecked_os


class MyCheck(AgentCheck):
    def check(self, _):
        unchecked_os.run([self.instance['binary']], capture_output=True)
"""


SINGLETON_WITH_WAIVER = """\
from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.os_wrapper import unchecked_os

# SKIP_OS_WRAPPER_VALIDATION: bundled asset, no config-derived path
DATA = unchecked_os.open('bundled.json')


class MyCheck(AgentCheck):
    pass
"""


RAW_OPEN_WITH_WAIVER = """\
from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        # SKIP_OS_WRAPPER_VALIDATION: reads a fixed, non-config path
        with open('/proc/uptime') as f:
            f.read()
"""


METHOD_NAMED_OPEN = """\
from datadog_checks.base import AgentCheck


class FileDescriptor:
    def open(self, dir):
        return self.fd

    async def open_async(self):
        return None


class MyCheck(AgentCheck):
    def check(self, _):
        with self.os.open('x') as f:
            f.read()
"""


STRING_AND_DOCSTRING_MENTIONS = '''\
from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    """Historically this used open() and subprocess.run() directly."""

    MESSAGE = "call open( to read"

    def check(self, _):
        self.os.run(['ls'])
'''


MULTILINE_WAIVER = """\
import os

from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        # SKIP_OS_WRAPPER_VALIDATION: fixed literal probe with no config input,
        # and it needs a shell for the redirect. The config-derived path below
        # does go through the interface.
        os.system('setsid sudo -l < /dev/null')
"""


WAIVER_SEPARATED_BY_BLANK_LINE = """\
import os

from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        # SKIP_OS_WRAPPER_VALIDATION: too far away to apply

        os.system('rm -rf /')
"""


FROM_IMPORT_EVASION = """\
from os import scandir
from os.path import exists

from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        if exists(self.instance['path']):
            for entry in scandir(self.instance['path']):
                print(entry)
"""


ALIASED_IMPORT_EVASION = """\
from subprocess import run as run_cmd

from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        run_cmd([self.instance['binary']])
"""


UNRELATED_FROM_IMPORT = """\
from os import environ
from os.path import basename, join

from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        return join(basename(environ['HOME']), 'x')
"""


RAW_OS_OPEN = """\
import os

from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        fd = os.open(self.instance['path'], os.O_RDONLY)
        os.close(fd)
"""

MODULE_ALIAS_EVASION = """\
import os.path as osp
import subprocess as sp
from os import path

from datadog_checks.base import AgentCheck


class MyCheck(AgentCheck):
    def check(self, _):
        if osp.exists(self.instance['path']) and path.isfile(self.instance['path']):
            sp.run([self.instance['binary']])
"""

BASE_SUBPROCESS_HELPER = """\
from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.subprocess_output import get_subprocess_output


class MyCheck(AgentCheck):
    def check(self, _):
        get_subprocess_output([self.instance['binary']], self.log)
"""

BASE_SUBPROCESS_HELPER_MODULE = """\
from datadog_checks.base import AgentCheck
from datadog_checks.base.utils import subprocess_output as so


class MyCheck(AgentCheck):
    def check(self, _):
        so.get_subprocess_output([self.instance['binary']], self.log)
"""

INLINE_WAIVER_NEAR_FILE_HEADER = """\
import os
os.path.exists('/proc/uptime')  # SKIP_OS_WRAPPER_VALIDATION: fixed path

with open(CONFIG_PATH) as f:
    pass
"""

FILE_WAIVER = """\
# (C) Vendor
# SKIP_OS_WRAPPER_VALIDATION: vendored third-party client, not check code
import subprocess

subprocess.run(['ls'])
"""

UNPARSEABLE = """\
print 'python 2'
"""

SINGLETON_IN_HELPER_MODULE = """\
from datadog_checks.base.utils.os_wrapper import unchecked_os

DATA = unchecked_os.open('bundled.json')
"""


SINGLETON_ALIASED = """\
from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.os_wrapper import unchecked_os as uos


class MyCheck(AgentCheck):
    def check(self, _):
        uos.open(self.instance['path'])
"""

SINGLETON_MODULE_QUALIFIED = """\
from datadog_checks.base import AgentCheck
from datadog_checks.base.utils import os_wrapper


class MyCheck(AgentCheck):
    def check(self, _):
        os_wrapper.unchecked_os.run([self.instance['binary']])
"""

SINGLETON_PASSED_TO_HELPER = """\
from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.os_wrapper import unchecked_os

from .helpers import read_config


class MyCheck(AgentCheck):
    def check(self, _):
        read_config(unchecked_os, self.instance['path'])
"""

SINGLETON_IN_PDH_CHECK = """\
from datadog_checks.base.checks.win.winpdh_base import PDHBaseCheck
from datadog_checks.base.utils.os_wrapper import unchecked_os


class MyCheck(PDHBaseCheck):
    def check(self, _):
        unchecked_os.open(self.instance['path'])
"""


def _write_check(repo_path, name, source):
    write_file(repo_path / name, 'manifest.json', '{}')
    write_file(repo_path / name / 'datadog_checks' / name, '__init__.py', '')
    write_file(repo_path / name / 'datadog_checks' / name, 'check.py', source)


@pytest.fixture
def repo_with(fake_repo):
    def _make(name, source):
        _write_check(fake_repo.path, name, source)
        return fake_repo

    return _make


@pytest.mark.parametrize(
    'source, expected',
    [
        pytest.param(RAW_OPEN, ['open('], id='raw-open'),
        pytest.param(RAW_SUBPROCESS, ['subprocess.run'], id='raw-subprocess'),
        pytest.param(RAW_OS_OPEN, ['os.open'], id='raw-os-open'),
        pytest.param(SINGLETON_IN_CHECK_CLASS, ['unchecked_os', 'self.os'], id='singleton-in-check-module'),
        pytest.param(SINGLETON_ALIASED, ['unchecked_os'], id='singleton-aliased'),
        pytest.param(SINGLETON_MODULE_QUALIFIED, ['unchecked_os'], id='singleton-module-qualified'),
        # Passing the singleton to a helper hands it the same no-op validator.
        pytest.param(SINGLETON_PASSED_TO_HELPER, ['unchecked_os'], id='singleton-passed-to-helper'),
        pytest.param(SINGLETON_IN_PDH_CHECK, ['unchecked_os'], id='singleton-in-pdh-check'),
        # `from os import scandir` evades dotted-name matching.
        pytest.param(FROM_IMPORT_EVASION, ['os.scandir', 'os.path.exists'], id='from-import'),
        pytest.param(ALIASED_IMPORT_EVASION, ['subprocess.run'], id='from-import-alias'),
        pytest.param(MODULE_ALIAS_EVASION, ['os.path.exists', 'os.path.isfile', 'subprocess.run'], id='module-alias'),
        # The wrapper's get_subprocess_output delegates to this helper; calling it directly skips validation.
        pytest.param(BASE_SUBPROCESS_HELPER, ['get_subprocess_output'], id='base-subprocess-helper'),
        pytest.param(BASE_SUBPROCESS_HELPER_MODULE, ['get_subprocess_output'], id='base-subprocess-helper-module'),
        # The waiver must be attached to the call, not merely nearby.
        pytest.param(WAIVER_SEPARATED_BY_BLANK_LINE, ['os.system'], id='waiver-separated-by-blank-line'),
        # An inline waiver on an early code line must not waive the rest of the file.
        pytest.param(INLINE_WAIVER_NEAR_FILE_HEADER, ['check.py:4'], id='inline-waiver-is-not-a-file-waiver'),
        # Silently skipping an unparseable file would hide all of its I/O.
        pytest.param(UNPARSEABLE, ['could not be parsed'], id='unparseable'),
    ],
)
def test_violation_is_flagged(repo_with, ddev, source, expected):
    repo_with('bad', source)
    result = ddev('validate', 'os-wrapper', 'bad')
    assert result.exit_code == 1, result.output
    for text in expected:
        assert text in result.output


@pytest.mark.parametrize(
    'source',
    [
        pytest.param(COMPLIANT, id='compliant'),
        pytest.param(RAW_OPEN_WITH_WAIVER, id='inline-waiver'),
        pytest.param(SINGLETON_WITH_WAIVER, id='singleton-in-check-module-with-waiver'),
        pytest.param(SINGLETON_IN_HELPER_MODULE, id='singleton-in-helper-module'),
        # A justification often needs more than one line; the whole contiguous comment block counts.
        pytest.param(MULTILINE_WAIVER, id='multiline-waiver'),
        pytest.param(FILE_WAIVER, id='file-waiver'),
        # `def open(...)` is a definition, not a call into the stdlib.
        pytest.param(METHOD_NAMED_OPEN, id='method-named-open'),
        pytest.param(STRING_AND_DOCSTRING_MENTIONS, id='string-mentions'),
        # join/basename/environ do no I/O.
        pytest.param(UNRELATED_FROM_IMPORT, id='unrelated-from-imports'),
    ],
)
def test_allowed_source_passes(repo_with, ddev, source):
    repo_with('ok', source)
    result = ddev('validate', 'os-wrapper', 'ok')
    assert result.exit_code == 0, result.output


def test_config_models_are_ignored(fake_repo, ddev):
    write_file(fake_repo.path / 'gen', 'manifest.json', '{}')
    write_file(fake_repo.path / 'gen' / 'datadog_checks' / 'gen', '__init__.py', '')
    write_file(
        fake_repo.path / 'gen' / 'datadog_checks' / 'gen' / 'config_models',
        'instance.py',
        "with open('x') as f:\n    pass\n",
    )
    result = ddev('validate', 'os-wrapper', 'gen')
    assert result.exit_code == 0, result.output


def test_excluded_integration_is_skipped(repo_with, fake_repo, ddev):
    repo_with('bad', RAW_OPEN)
    write_file(
        fake_repo.path / '.ddev',
        'config.toml',
        '[overrides.validate.os-wrapper]\nexclude = ["bad"]\n',
    )
    result = ddev('validate', 'os-wrapper', 'bad')
    assert result.exit_code == 0, result.output
