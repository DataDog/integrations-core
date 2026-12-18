# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from dataclasses import replace
from datetime import timedelta

import pytest

from ddev.ai.catalog_service import CatalogEntry, CatalogListing, ModelCatalogService, SupportStatus
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import RunEvents
from ddev.cli.meta.ai.tui.app import TogoApp


def test_list_models_uses_curated_models_without_login_on_direct_route(ddev, monkeypatch, mocker):
    monkeypatch.setattr(ddev, 'mix_stderr', False)
    monkeypatch.setenv('COLUMNS', '120')
    launch = mocker.patch.object(TogoApp, 'run')
    find_auth = mocker.patch('ddev.utils.dd_auth.find_dd_auth')

    result = ddev('meta', 'ai', 'list-models', '--refresh')

    assert result.exit_code == 0, result.output
    assert any('supported' in row and 'claude-sonnet-5' in row for row in result.stdout.splitlines())
    assert 'Requested route: direct.' in result.stderr
    assert 'Showing curated models for the direct route.' in result.stderr
    launch.assert_not_called()
    find_auth.assert_not_called()


@pytest.mark.parametrize('show_all', [False, True], ids=['default', 'all'])
def test_list_models_separates_uncurated_ids_from_curated_models(ddev, monkeypatch: pytest.MonkeyPatch, show_all: bool):
    support_note = 'Advertised by the Gateway; inference access not checked.'
    sonnet = CatalogEntry(
        canonical='claude-sonnet-5',
        aliases=('sonnet',),
        provider='anthropic',
        protocol='anthropic-messages',
        wire_id='anthropic/claude-sonnet-5',
        context_window=1_000_000,
        max_input_tokens=900_000,
        max_output_tokens=128_000,
        status=SupportStatus.SUPPORTED,
        reason=support_note,
    )
    haiku = replace(sonnet, canonical='claude-haiku-4-5', aliases=('haiku',), wire_id='anthropic/claude-haiku-4-5')
    uncurated_id = 'anthropic/uncurated'
    uncurated = CatalogEntry(
        None, (), None, None, uncurated_id, None, None, None, SupportStatus.UNSUPPORTED, 'No curated Togo binding.'
    )

    async def list_models(self: ModelCatalogService, events: RunEvents, *, refresh: bool) -> CatalogListing:
        return CatalogListing(Route.AI_GATEWAY, (sonnet, haiku, uncurated), age=timedelta(minutes=1))

    monkeypatch.setattr(ModelCatalogService, 'list_models', list_models)
    monkeypatch.setenv('COLUMNS', '120')

    args = ('--all',) if show_all else ()
    result = ddev('meta', 'ai', 'list-models', *args)

    assert result.exit_code == 0, result.output
    table, notes = result.stdout.split(support_note)
    assert 'Wire ID' in table and 'Max output' in table
    assert 'anthropic/claude-sonnet-5' in table
    assert '1,000,000' in table and '900,000' in table and '128,000' in table
    assert uncurated_id not in table
    assert 'Advertised IDs with no curated Togo binding: 1.' in notes
    if show_all:
        assert uncurated_id in notes
    else:
        assert uncurated_id not in notes
        assert 'Use --all to list them.' in notes


def test_list_models_shows_snapshot_age_and_warning_on_failed_refresh(ddev, monkeypatch):
    async def list_models(self: ModelCatalogService, events: RunEvents, *, refresh: bool) -> CatalogListing:
        assert refresh
        return CatalogListing(Route.AI_GATEWAY, (), age=timedelta(hours=25), error='Gateway unavailable')

    monkeypatch.setattr(ddev, 'mix_stderr', False)
    monkeypatch.setattr(ModelCatalogService, 'list_models', list_models)

    result = ddev('meta', 'ai', 'list-models', '--refresh')

    assert result.exit_code == 0, result.output
    assert 'stale, refreshed 1500 min ago' in result.stderr
    assert 'Gateway unavailable' in result.stderr


def test_list_models_reports_invalid_ai_config(ddev, config_file):
    config_file.model.ai.use_ai_gateway = 'invalid'
    config_file.save()

    result = ddev('meta', 'ai', 'list-models')

    assert result.exit_code == 1, result.output
    assert 'use_ai_gateway' in result.output
    assert 'must be a boolean' in result.output
