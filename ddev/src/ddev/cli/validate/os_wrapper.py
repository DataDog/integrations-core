# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Guard against erosion of the OS wrapper seam.

Two regressions are cheap to introduce and invisible in tests:

1. A raw ``open()``/``subprocess`` call reintroduces unmediated I/O, so a
   config-derived path bypasses validation entirely.
2. A check module reaches for the module-level ``unchecked_os`` singleton, which
   is permanently bound to the no-op validator. That passes every existing test
   while enforcing nothing, which is worse than an obvious bypass because it
   looks like coverage.

Both are legitimate in narrow cases, so an inline ``# SKIP_OS_WRAPPER_VALIDATION``
waiver is honored on the offending line or in the comment block above it, forcing
the decision to be written down. A waiver in the leading comment block of a file
waives the whole file.

Detection is AST-based: a method named ``open``, or the word in a docstring, is
not a call and must not be reported.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    import ast

    from ddev.cli.application import Application

WAIVER = 'SKIP_OS_WRAPPER_VALIDATION'

# Dotted stdlib call targets that must go through the interface instead.
MEDIATED_CALLS = frozenset(
    {
        'subprocess.run',
        'subprocess.Popen',
        'subprocess.call',
        'subprocess.check_output',
        'subprocess.check_call',
        'os.open',
        'os.popen',
        'os.access',
        'os.stat',
        'os.listdir',
        'os.scandir',
        'os.walk',
        'os.remove',
        'os.unlink',
        'os.rename',
        'os.system',
        'os.path.exists',
        'os.path.isfile',
        'os.path.isdir',
        'os.path.islink',
        'os.path.getsize',
        'os.path.realpath',
        'glob.glob',
        'shutil.copy',
        'shutil.which',
        'datadog_checks.base.utils.subprocess_output.get_subprocess_output',
    }
)

# Every base class in datadog_checks.base that derives from AgentCheck.
CHECK_BASE_NAMES = frozenset(
    {
        'AgentCheck',
        'DatabaseCheck',
        'GenericPrometheusCheck',
        'KubeLeaderElectionBaseCheck',
        'KubeletBase',
        'LogCrawlerCheck',
        'NetworkCheck',
        'OpenMetricsBaseCheck',
        'OpenMetricsBaseCheckV2',
        'PDHBaseCheck',
        'PerfCountersBaseCheck',
        'PerfCountersBaseCheckWithLegacySupport',
        'PrometheusCheck',
        'WinWMICheck',
    }
)

OS_WRAPPER_MODULE = 'datadog_checks.base.utils.os_wrapper'
SINGLETON = 'unchecked_os'

# `from os import scandir` binds a bare name that dotted matching cannot see, so
# these imports are tracked and their local names resolved back to dotted form.
MEDIATED_MEMBERS = {
    'os': {'listdir', 'scandir', 'walk', 'remove', 'unlink', 'rename', 'system', 'open', 'popen', 'access', 'stat'},
    'os.path': {'exists', 'isfile', 'isdir', 'islink', 'getsize', 'realpath'},
    'subprocess': {'run', 'Popen', 'call', 'check_output', 'check_call'},
    'shutil': {'copy', 'which'},
    'glob': {'glob'},
    # The wrapper's get_subprocess_output delegates to this helper, so calling it directly bypasses validation.
    'datadog_checks.base.utils.subprocess_output': {'get_subprocess_output'},
}

# Modules whose attributes are mediated. `import subprocess as sp` and `from os import path`
# bind them under another name, which is resolved back to the canonical one.
MEDIATED_MODULES = frozenset(
    {'os', 'os.path', 'subprocess', 'shutil', 'glob', 'datadog_checks.base.utils.subprocess_output'}
)


def _imported_aliases(tree: ast.Module) -> dict[str, str]:
    """Map locally bound names to the dotted mediated call they refer to."""
    import ast

    aliases = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module not in MEDIATED_MEMBERS:
            continue
        members = MEDIATED_MEMBERS[node.module]
        for imported in node.names:
            if imported.name in members:
                aliases[imported.asname or imported.name] = f'{node.module}.{imported.name}'
    return aliases


def _module_aliases(tree: ast.Module) -> dict[str, str]:
    """Map local names bound to a mediated module, such as `sp` in `import subprocess as sp`.

    The OS wrapper module is tracked too, so `os_wrapper.unchecked_os` resolves to the singleton.
    """
    import ast

    tracked = MEDIATED_MODULES | {OS_WRAPPER_MODULE}
    modules = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for imported in node.names:
                if imported.asname and imported.name in tracked:
                    modules[imported.asname] = imported.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for imported in node.names:
                qualified = f'{node.module}.{imported.name}'
                if qualified in tracked:
                    modules[imported.asname or imported.name] = qualified
    return modules


def _singleton_names(tree: ast.Module) -> set[str]:
    """Local names bound to the `unchecked_os` singleton, including `import ... as` aliases."""
    import ast

    names = {SINGLETON}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == OS_WRAPPER_MODULE:
            names.update(imported.asname or imported.name for imported in node.names if imported.name == SINGLETON)
    return names


def _singleton_references(tree: ast.Module, modules: dict[str, str]) -> list[int]:
    """Line numbers of every reference to the singleton, whether called, passed or assigned."""
    import ast

    names = _singleton_names(tree)
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in names:
            lines.append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr == SINGLETON:
            if _dotted_name(node.value, modules) == OS_WRAPPER_MODULE:
                lines.append(node.lineno)
    return lines


def _dotted_name(node: ast.AST, modules: dict[str, str] | None = None) -> str | None:
    """Render an attribute/name chain such as `os.path.exists` as a string.

    A leading name bound to a mediated module is rewritten to that module's
    canonical name, so `sp.run` renders as `subprocess.run`.
    """
    import ast

    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append((modules or {}).get(node.id, node.id))
    return '.'.join(reversed(parts))


def _defines_check_class(tree: ast.Module) -> bool:
    import ast

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            name = _dotted_name(base)
            if name and name.split('.')[-1] in CHECK_BASE_NAMES:
                return True
    return False


def _has_file_waiver(lines: list[str]) -> bool:
    """True when the leading comment block of the file carries a waiver (used for vendored code).

    Only comments before the first statement count, so an inline waiver on an
    early line of code cannot waive the whole file.
    """
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith('#'):
            return False
        if WAIVER in stripped:
            return True
    return False


def validate_file(path: str, display_path: str | None = None) -> list[str]:
    """Return one message per unwaived violation in `path`, reported as `display_path`."""
    import ast
    import warnings

    shown = display_path or path
    try:
        with open(path, encoding='utf-8') as f:
            content = f.read()
    except UnicodeDecodeError as e:
        return [f'{shown}: could not be decoded as UTF-8, so its I/O cannot be validated: {e}']

    lines = content.splitlines()
    if _has_file_waiver(lines):
        return []

    try:
        with warnings.catch_warnings():
            # Invalid escape sequences in the scanned code are not this validation's concern.
            warnings.simplefilter('ignore', SyntaxWarning)
            tree = ast.parse(content, filename=path)
    except SyntaxError as e:
        return [
            f'{shown}:{e.lineno}: could not be parsed, so its I/O cannot be validated: {e.msg}. '
            f'Exclude the integration under `[overrides.validate.os-wrapper]` if it ships vendored code.'
        ]

    def waived(lineno: int) -> bool:
        """True when the call carries a waiver, inline or in the comment block above it.

        The whole contiguous run of comment lines directly above the call is
        considered, since a justification usually needs more than one line. A
        blank line breaks the association, so a waiver cannot apply to a call it
        is merely near.
        """
        index = lineno - 1
        if index >= len(lines):
            return False
        if WAIVER in lines[index]:
            return True
        cursor = index - 1
        while cursor >= 0 and lines[cursor].lstrip().startswith('#'):
            if WAIVER in lines[cursor]:
                return True
            cursor -= 1
        return False

    errors = []
    check_module = _defines_check_class(tree)
    aliases = _imported_aliases(tree)
    modules = _module_aliases(tree)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        target = node.func
        if isinstance(target, ast.Name) and target.id == 'open' and 'open' not in aliases:
            if not waived(node.lineno):
                errors.append(
                    f'{shown}:{node.lineno}: uses `open(` directly; route it through '
                    f'`self.os.open` so config-derived paths are validated. If the path '
                    f'cannot come from config, add an inline `# {WAIVER}` comment.'
                )
            continue

        # A bare name bound by `from os import scandir` refers to the same call.
        if isinstance(target, ast.Name) and target.id in aliases:
            if not waived(node.lineno):
                errors.append(
                    f'{shown}:{node.lineno}: uses `{aliases[target.id]}` directly (imported as '
                    f'`{target.id}`); route it through `self.os` so config-derived paths are '
                    f'validated. If the path cannot come from config, add an inline `# {WAIVER}` comment.'
                )
            continue

        dotted = _dotted_name(target, modules)
        if dotted is None:
            continue

        if dotted in MEDIATED_CALLS and not waived(node.lineno):
            errors.append(
                f'{shown}:{node.lineno}: uses `{dotted}` directly; route it through '
                f'`self.os` so config-derived paths are validated. If the path cannot '
                f'come from config, add an inline `# {WAIVER}` comment.'
            )

    if check_module:
        for lineno in _singleton_references(tree, modules):
            if not waived(lineno):
                errors.append(
                    f'{shown}:{lineno}: uses the module-level `unchecked_os` singleton in a check '
                    f'module. That singleton is bound to the no-op validator and can never enforce '
                    f'anything. Use `self.os`, or pass it into module-level helpers. If this '
                    f'path cannot come from config, add an inline `# {WAIVER}` comment.'
                )

    return errors


@click.command(short_help='Validate OS wrapper usage')
@click.argument('integrations', nargs=-1)
@click.pass_obj
def os_wrapper(app: Application, integrations: tuple[str, ...]):
    """Validate that integrations reach the filesystem and subprocesses through
    the OS wrapper rather than raw stdlib calls or the unenforcing
    module-level singleton.

    If `integrations` is specified, only those will be validated; 'all' validates
    every integration.
    """
    validation_tracker = app.create_validation_tracker('OS wrapper validation')

    excluded = set(app.repo.config.get('/overrides/validate/os-wrapper/exclude', []))
    for integration in app.repo.integrations.iter(integrations):
        if integration.name in excluded or not integration.is_integration:
            continue

        errors: list[str] = []
        for file in integration.package_files():
            # config_models are generated from spec.yaml and are not hand-edited.
            if 'config_models' in file.relative_to(integration.path).parts:
                continue
            errors.extend(validate_file(str(file), str(file.relative_to(app.repo.path))))

        if errors:
            validation_tracker.error((integration.display_name,), message='\n'.join(errors))
        else:
            validation_tracker.success()

    validation_tracker.display()
    if validation_tracker.errors:
        app.abort()
