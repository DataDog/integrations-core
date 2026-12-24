# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import re

import click

from ddev.cli.application import Application

DIRECTORY_NAME = re.compile(r'[a-z0-9](?:[a-z0-9_-]*[a-z0-9])?')

# Existing directories predate the reserved prefix. Renaming them would break releases.
EXISTING_NAMES = {
    'integrations-core': {'datadog_agent', 'datadog_cluster_agent', 'datadog_csi_driver', 'datadog_operator'},
    'integrations-extras': set(),
    'marketplace': {'datadog_monitor_importer_by_orus_group', 'datadog_professional_service_by_dxhero'},
}


def _existing_names(app: Application) -> set[str] | None:
    allowed = EXISTING_NAMES.get(app.repo.full_name)
    if allowed is not None:
        return allowed

    from tomllib import TOMLDecodeError

    from ddev.repo.constants import FULL_NAMES
    from ddev.utils.metadata import InvalidMetadataError, PyProjectNotFoundError, pyproject_metadata

    try:
        metadata = pyproject_metadata(app.repo.git)
    except (InvalidMetadataError, OSError, PyProjectNotFoundError, TOMLDecodeError):
        return None
    if metadata is None:
        return None
    return EXISTING_NAMES.get(FULL_NAMES.get(metadata.repo.value, metadata.repo.value))


@click.command('integration-style', short_help='Validate integration directory names and Python style')
@click.argument('integrations', nargs=-1)
@click.option('--verbose', '-v', is_flag=True, help='Warn about the deprecated instance argument to check().')
@click.pass_obj
def integration_style(app: Application, integrations: tuple[str, ...], verbose: bool):
    """Validate every integration directory name.

    With -v, check Python style for the selected integrations (changed by default).
    Pass all to check Python style in every integration.
    """
    if not app.repo.path.is_dir():
        app.abort(f'Repository not found: {app.repo.path}. Use --here to validate the current checkout.')

    allowed = _existing_names(app)
    tracker = app.create_validation_tracker('Integration style')
    # Git can quote a changed path even when only the filename needs escaping.
    for integration in app.repo.integrations.iter(('all',)):
        name = integration.name
        if allowed is not None and name.lower().startswith('datadog') and name not in allowed:
            tracker.error(
                (name, 'Directory name'),
                message=(
                    "Choose a name that does not start with 'datadog'. "
                    "Wheel names already include the 'datadog-' prefix."
                ),
            )
        elif not DIRECTORY_NAME.fullmatch(name):
            tracker.error(
                (name, 'Directory name'),
                message=(
                    'Use only lowercase ASCII letters, digits, underscores and hyphens. '
                    'Start and end the directory name with a letter or digit.'
                ),
            )
        else:
            tracker.success()

    if verbose:
        selection = tuple(name.lower() if name.lower() in {'all', 'changed'} else name for name in integrations)
        try:
            selected = list(app.repo.integrations.iter(selection))
        except OSError as error:
            tracker.display()
            app.abort(f'Unable to select integrations for Python style validation: {error}')

        app.display_info(f'Validating Python style for {len(selected)} integrations...')
        for integration in selected:
            for file in (integration.path / 'datadog_checks').rglob('*.py'):
                if file.is_file() and 'def check(self, instance):' in file.read_text():
                    message = (
                        'The instance argument in the `check()` function is going to be '
                        'deprecated in Agent 8. Please use `self.instance` instead.'
                    )
                    tracker.warning((integration.name, str(file.relative_to(integration.path))), message=message)
                    app.annotate_warning(str(file), message)

    tracker.display()
    if tracker.errors:
        app.abort()
