# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from io import StringIO
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from ddev.cli.application import Application

# Extra entries in the agent changelog
CHANGELOG_MANUAL_ENTRIES = {
    '7.30.1': [
        '* Revert requests bump back to 2.22.0 [#9912](https://github.com/DataDog/integrations-core/pull/9912)',
    ]
}

DISPLAY_NAME_MAPPING = {
    # `Mesos` tile was migrated into `Mesos Slave`, so the display name must be manually changed
    'Mesos': 'Mesos Slave'
}

# Display names of integrations deleted from the repository, whose manifests can no longer be read.
REMOVED_INTEGRATIONS = {
    # name --> display name
    'do_query_actions': 'DO Query Actions',
    # These integrations are restricted from public distribution.
    # The CloudFront distribution blocks access to their wheels:
    # https://datadoghq.atlassian.net/wiki/spaces/AI/pages/6261571609
    'kaspersky': 'Kaspersky',
    'trend_micro_cloud_one': 'Trend Micro Cloud One',
}


@click.command(
    short_help="Provide a list of updated checks on a given Datadog Agent version, in changelog form",
)
@click.option('--since', help="Initial Agent version", default='6.3.0')
@click.option('--to', help="Final Agent version")
@click.option(
    '--write', '-w', is_flag=True, help="Write to the changelog file, if omitted contents will be printed to stdout"
)
@click.option('--force', '-f', is_flag=True, default=False, help="Replace an existing file")
@click.pass_obj
def changelog(app: Application, since: str, to: str, write: bool, force: bool):
    """
    Generates a markdown file containing the list of checks that changed for a
    given Agent release. Agent version numbers are derived inspecting tags on
    `integrations-core` so running this tool might provide unexpected results
    if the repo is not up to date with the Agent release process.

    If neither `--since` or `--to` are passed (the most common use case), the
    tool will generate the whole changelog since Agent version 6.3.0
    (before that point we don't have enough information to build the log).
    """
    from ddev.cli.release.agent.common import get_changes_per_agent

    app.repo.git.fetch_tags()

    try:
        changes_per_agent = get_changes_per_agent(app.repo, since, to)
    except ValueError as exc:
        app.abort(str(exc))

    # store the changelog in memory
    changelog_contents = StringIO()

    # prepare the links
    agent_changelog_url = 'https://github.com/DataDog/datadog-agent/blob/master/CHANGELOG.rst#{}'
    check_changelog_url = 'https://github.com/DataDog/integrations-core/blob/master/{}/CHANGELOG.md'

    # go through all the agent releases
    for agent, version_changes in changes_per_agent.items():
        url = agent_changelog_url.format(agent.replace('.', ''))  # Github removes dots from the anchor
        changelog_contents.write(f'## Datadog Agent version [{agent}]({url})\n\n')

        if not version_changes and not CHANGELOG_MANUAL_ENTRIES.get(agent):
            changelog_contents.write('* There were no integration updates for this version of the Agent.\n\n')
        else:
            for entry in CHANGELOG_MANUAL_ENTRIES.get(agent, []):
                changelog_contents.write(f'{entry}\n')

            new_integration = any(ver[1] for ver in version_changes.values())
            if new_integration:
                changelog_contents.write('### New Integrations\n')
                for name, ver in version_changes.items():
                    if ver[1]:
                        display_name = get_display_name(app, name)
                        changelog_url = check_changelog_url.format(name)
                        changelog_contents.write(f'* {display_name} [{ver[0]}]({changelog_url})\n')

            new_change = any(not ver[1] for ver in version_changes.values())
            if new_change:
                changelog_contents.write("### Integration Updates\n")
                for name, ver in version_changes.items():
                    if not ver[1]:
                        display_name = get_display_name(app, name)
                        breaking_notice = " **BREAKING CHANGE**" if ver[2] else ""
                        changelog_url = check_changelog_url.format(name)
                        changelog_contents.write(f'* {display_name} [{ver[0]}]({changelog_url}){breaking_notice}\n')
            # add an extra line to separate the release block
            changelog_contents.write('\n')

    # save the changelog on disk if --write was passed
    if write:
        dest = app.repo.agent_changelog
        # don't overwrite an existing file
        if dest.exists() and not force:
            msg = "Output file {} already exists, run the command again with --force to overwrite"
            app.abort(msg.format(dest))

        dest.write_text(changelog_contents.getvalue())
    else:
        app.display(changelog_contents.getvalue())


def get_display_name(app: Application, name: str) -> str:
    try:
        display_name = app.repo.integrations.get(name).display_name
        display_name = DISPLAY_NAME_MAPPING.get(display_name, display_name)
    # OSError is raised if the integration path does not exist - likely a deleted or migrated integration
    except OSError:
        display_name = REMOVED_INTEGRATIONS.get(name, name)

    return display_name
