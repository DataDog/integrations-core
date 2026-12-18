# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from collections.abc import Callable

    from ddev.ai.catalog_service import CatalogListing, ModelCatalogService
    from ddev.ai.run_events import RunEvents
    from ddev.cli.application import Application


@click.command('list-models')
@click.option('--refresh', is_flag=True, help='Fetch the AI Gateway catalog even when its snapshot is current.')
@click.option('--all', 'show_all', is_flag=True, help='Also list advertised IDs without a curated Togo binding.')
@click.pass_obj
def list_models(app: Application, refresh: bool, show_all: bool) -> None:
    """List curated Togo models and compare them with the AI Gateway catalog."""
    service = _catalog_service(app)
    listing = asyncio.run(service.list_models(_progress_events(app.display_waiting), refresh=refresh))
    _show_catalog(app, listing)
    _show_models(app, listing, show_all=show_all)
    if listing.error:
        app.display_warning(listing.error, markup=False)


def _show_models(app: Application, listing: CatalogListing, *, show_all: bool) -> None:
    from rich import box
    from rich.table import Table
    from rich.text import Text

    from ddev.ai.catalog_service import SupportStatus

    protocols = {entry.protocol for entry in listing.entries if entry.protocol}
    show_protocol_column = len(protocols) > 1
    table = Table(box=box.SIMPLE_HEAD, collapse_padding=True, pad_edge=False)
    for name in ('Status', 'Name', 'Wire ID', 'Aliases'):
        table.add_column(name, overflow='fold')
    if show_protocol_column:
        table.add_column('Protocol', overflow='fold')
    for name in ('Context', 'Max input', 'Max output'):
        table.add_column(name, justify='right')

    support_note = None
    model_notes = []
    for entry in listing.entries:
        if entry.canonical is None:
            continue
        protocol_cell = (Text(entry.protocol or '—'),) if show_protocol_column else ()
        table.add_row(
            entry.status,
            Text(entry.canonical),
            Text(entry.wire_id or '—'),
            Text(', '.join(entry.aliases) or '—'),
            *protocol_cell,
            _format_tokens(entry.context_window),
            _format_tokens(entry.max_input_tokens),
            _format_tokens(entry.max_output_tokens),
        )
        if entry.status is SupportStatus.SUPPORTED:
            support_note = entry.reason
        elif entry.reason:
            model_notes.append(f'{entry.canonical}: {entry.reason}')
    if table.row_count:
        app.output(table)
        protocol_note = f' Protocol: {next(iter(protocols))}.' if len(protocols) == 1 else ''
        click.echo(f'Limits are in tokens.{protocol_note}')
    if support_note:
        click.echo(support_note)
    for note in model_notes:
        click.echo(note)
    uncurated_ids = [
        entry.wire_id for entry in listing.entries if entry.canonical is None and entry.wire_id is not None
    ]
    if uncurated_ids:
        summary = f'Advertised IDs with no curated Togo binding: {len(uncurated_ids)}.'
        click.echo(f'\n{summary}' if show_all else f'\n{summary} Use --all to list them.')
        if show_all:
            for wire_id in uncurated_ids:
                click.echo(f'  {wire_id}')


def _format_tokens(value: int | None) -> str:
    return f'{value:,}' if value is not None else '—'


def _catalog_service(app: Application) -> ModelCatalogService:
    from platformdirs import user_cache_dir

    from ddev.ai.agent.registry import build_agent_provider_registry
    from ddev.ai.catalog_service import ModelCatalogService
    from ddev.config.model import ConfigurationError

    try:
        registry = build_agent_provider_registry(app.config.ai)
    except (ConfigurationError, ValueError) as error:
        app.abort(str(error), markup=False)
    return ModelCatalogService(registry, Path(user_cache_dir('ddev', appauthor=False)) / 'togo' / 'models')


def _show_catalog(app: Application, listing: CatalogListing) -> None:
    from ddev.ai.model_catalog import Route

    app.display_info(f'Requested route: {listing.route}.')
    if listing.age is not None:
        age = int(listing.age.total_seconds() // 60)
        freshness = 'stale' if listing.stale else 'current'
        app.display_info(f'Gateway catalog: {freshness}, refreshed {age} min ago.')
    elif listing.route is Route.AI_GATEWAY:
        app.display_info('No AI Gateway snapshot available. Showing curated models.')
    else:
        app.display_info('Showing curated models for the direct route.')


def _progress_events(show_waiting: Callable[[str], None]) -> RunEvents:
    from ddev.ai.run_events import RunEvents
    from ddev.ai.runtime.notices import GatewayLoginPending

    async def show_login(notice: GatewayLoginPending) -> None:
        if notice.pending:
            show_waiting('Waiting for dd-auth. Complete login in your browser if prompted.')

    events = RunEvents()
    events.subscribe(GatewayLoginPending, show_login)
    return events
