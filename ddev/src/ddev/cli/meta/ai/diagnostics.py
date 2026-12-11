# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from ddev.ai.catalog_service import CatalogListing, ModelCatalogService
    from ddev.ai.run_events import RunEvents
    from ddev.cli.application import Application


@click.group('models')
def models_group() -> None:
    """List and refresh model availability."""


@models_group.command('list')
@click.pass_obj
def list_models(app: Application) -> None:
    """List curated models and the cached Gateway catalog without logging in."""
    listing = _catalog_service(app).list_models()
    _show_catalog(listing)
    for entry in listing.entries:
        name = entry.canonical or entry.wire_id
        details = [value for value in (entry.wire_id if entry.canonical else None, entry.protocol) if value]
        if entry.aliases:
            details.append(f"aliases: {', '.join(entry.aliases)}")
        if entry.context_window is not None:
            details.append(f'context: {entry.context_window:,} tokens')
        if entry.max_input_tokens is not None:
            details.append(f'input limit: {entry.max_input_tokens:,} tokens')
        if entry.max_output_tokens is not None:
            details.append(f'output limit: {entry.max_output_tokens:,} tokens')
        if entry.reason:
            details.append(entry.reason)
        click.echo(f"{entry.status}  {name}  ({'; '.join(details)})")
    if listing.error:
        app.display_warning(listing.error, markup=False)


@models_group.command('refresh')
@click.pass_obj
def refresh_models(app: Application) -> None:
    """Refresh the Gateway catalog, keeping the old snapshot if refresh fails."""
    service = _catalog_service(app)
    click.echo('Refreshing the model catalog...', err=True)
    listing = asyncio.run(service.refresh(_progress_events()))
    _show_catalog(listing)
    if listing.error:
        app.abort(listing.error, markup=False)
    click.echo(f'Refreshed {len(listing.entries):,} catalog entries. Run ddev meta ai togo models list to see them.')


@click.group('auth')
def auth_group() -> None:
    """Diagnose model authentication."""


@auth_group.command('check')
@click.option('--flow', help='Check all agents declared by this flow.')
@click.option('--model', 'models', multiple=True, help='Check a canonical model or alias. Repeat to check more.')
@click.pass_obj
def check_auth(app: Application, flow: str | None, models: tuple[str, ...]) -> None:
    """Check access to selected models, or the provider defaults."""
    from ddev.ai.agent.registry import build_agent_provider_registry
    from ddev.ai.auth_service import AuthService
    from ddev.ai.config.errors import ConfigError
    from ddev.cli.meta.ai import flow_engine
    from ddev.config.model import ConfigurationError

    if flow is not None and models:
        raise click.UsageError('Use either --flow or --model, not both.')
    try:
        registry = build_agent_provider_registry(app.config.ai)
        service = AuthService(registry)
        if flow is None:
            agents = service.agents_for_models(models)
        else:
            engine, _ = flow_engine(app, registry)
            agents = engine.get_flow(flow).agents
    except (ConfigError, ConfigurationError, ValueError) as error:
        app.abort(str(error), markup=False)

    selection = f'flow {flow}' if flow is not None else 'selected models' if models else 'provider defaults'
    click.echo(f'Checking authentication for {selection}...', err=True)
    report = asyncio.run(service.check(agents, _progress_events()))
    if report.route is None:
        click.echo(f'Requested route: {report.requested}; no effective route.')
    else:
        click.echo(report.route.describe())
    for access in report.checks:
        matched = 'matched' if access.check.model_confirmed else 'not confirmed'
        click.echo(
            f'{access.agent}: {access.model} via {access.check.requested_model}, HTTP {access.check.status}; '
            f'response model {matched}.'
        )
    for failure in report.failures:
        click.echo(f'{failure.agent}: {failure.model}, HTTP {failure.status}; access check failed.')
    if report.error:
        app.abort(report.error, markup=False)
    if not report.checks and not report.failures:
        click.echo('No models selected; access was not checked.')
    elif not report.verified:
        app.abort('Access could not be confirmed for every selected model.', markup=False)
    elif report.route is not None and report.route.fallback_reason:
        click.echo('Direct fallback access check passed for the selected models.')
    else:
        click.echo('Access check passed for the selected models.')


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


def _show_catalog(listing: CatalogListing) -> None:
    from ddev.ai.model_catalog import Route

    click.echo(f'Requested route: {listing.route}.')
    if listing.age is not None:
        age = int(listing.age.total_seconds() // 60)
        freshness = 'stale' if listing.stale else 'current'
        click.echo(f'Gateway catalog: {freshness}, refreshed {age} min ago.')
    elif listing.route is Route.AI_GATEWAY:
        click.echo('Gateway catalog has not been refreshed for this scope. Showing curated models.')
    else:
        click.echo('Showing curated models for the direct route.')


def _progress_events() -> RunEvents:
    from ddev.ai.run_events import RunEvents
    from ddev.ai.runtime.notices import GatewayLoginPending

    async def show_login(notice: GatewayLoginPending) -> None:
        if notice.pending:
            click.echo('Waiting for dd-auth. Complete login in your browser if prompted.', err=True)

    events = RunEvents()
    events.subscribe(GatewayLoginPending, show_login)
    return events
