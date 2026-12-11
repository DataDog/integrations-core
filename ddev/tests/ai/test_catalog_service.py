# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest

from ddev.ai import catalog_service
from ddev.ai.agent.registry import build_agent_provider_registry
from ddev.ai.catalog_service import ModelCatalogService, SupportStatus
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.connections import GatewayConnection
from ddev.utils import dd_auth


def _catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModelCatalogService:
    registry = build_agent_provider_registry(
        SimpleNamespace(use_ai_gateway=True, models_catalog=None, anthropic_api_key=None)
    )
    monkeypatch.setattr(dd_auth, 'find_dd_auth', lambda: '/tools/dd-auth')
    monkeypatch.setattr(dd_auth, 'acquire_datadog_pat', AsyncMock(return_value='test-pat'))
    return ModelCatalogService(registry, tmp_path)


def _mock_gateway(monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx2.Request], httpx2.Response]) -> None:
    monkeypatch.setattr(
        catalog_service, 'GatewayConnection', partial(GatewayConnection, transport=httpx2.MockTransport(handler))
    )


async def test_refresh_merges_advertisements_and_curated_bindings_for_offline_listing(tmp_path, monkeypatch):
    catalog = _catalog(tmp_path, monkeypatch)

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.method == 'GET'
        assert request.url == 'https://ai-gateway.datadoghq.com/ai/v1/models'
        assert request.headers['authorization'] == 'Bearer test-pat'
        assert request.headers['ml-app-id'] == request.headers['x-dd-tag-ml_app'] == 'togo'
        return httpx2.Response(
            200,
            json={
                'data': [
                    {'id': 'anthropic/claude-sonnet-5', 'extra': 'test-pat'},
                    {'id': 'anthropic/unmapped'},
                ]
            },
        )

    _mock_gateway(monkeypatch, handle)
    refreshed = await catalog.refresh(RunEvents())
    assert refreshed.error is None
    assert 'test-pat' not in next(tmp_path.glob('*.json')).read_text()

    monkeypatch.setattr(dd_auth, 'find_dd_auth', Mock(side_effect=AssertionError('Listing must not invoke dd-auth')))
    cached = catalog.list_models()
    assert cached.fetched_at == refreshed.fetched_at
    assert cached.age is not None and not cached.stale
    entries = {entry.canonical or entry.wire_id: entry for entry in cached.entries}
    sonnet = entries['claude-sonnet-5']
    assert (sonnet.aliases, sonnet.context_window, sonnet.status) == (('sonnet',), 1_000_000, SupportStatus.SUPPORTED)
    assert entries['claude-sonnet-5-5'].status is SupportStatus.UNAVAILABLE
    unmapped = entries['anthropic/unmapped']
    assert unmapped.status is SupportStatus.UNSUPPORTED
    assert unmapped.canonical is unmapped.protocol is None


class InterruptedBody(httpx2.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"data": ['
        raise httpx2.ReadError('test-pat')


@pytest.mark.parametrize(
    ('response', 'message'),
    [
        (httpx2.Response(403, json={'message': 'test-pat'}), 'denied access (HTTP 403)'),
        (httpx2.Response(200, json={'data': {}}), 'invalid model catalog'),
        (httpx2.Response(200, stream=InterruptedBody()), 'startup connection failed'),
    ],
    ids=['forbidden', 'invalid-catalog', 'interrupted-body'],
)
async def test_failed_refresh_keeps_snapshot_and_reports_safe_error(tmp_path, monkeypatch, response, message):
    catalog = _catalog(tmp_path, monkeypatch)
    replies = iter([httpx2.Response(200, json={'data': [{'id': 'vendor/model'}]}), response])
    _mock_gateway(monkeypatch, lambda _: next(replies))
    original = await catalog.refresh(RunEvents())
    failed = await catalog.refresh(RunEvents())

    assert failed.error is not None and message in failed.error
    assert 'test-pat' not in failed.error
    assert failed.fetched_at == catalog.list_models().fetched_at == original.fetched_at
    assert failed.entries == catalog.list_models().entries == original.entries


async def test_offline_listing_does_not_use_other_gateway_orgs_snapshot(tmp_path, monkeypatch):
    catalog = _catalog(tmp_path, monkeypatch)
    _mock_gateway(monkeypatch, lambda _: httpx2.Response(200, json={'data': [{'id': 'vendor/model'}]}))
    assert (await catalog.refresh(RunEvents())).fetched_at is not None
    monkeypatch.setattr(
        catalog_service, 'GATEWAY_CATALOG_SCOPE', replace(catalog_service.GATEWAY_CATALOG_SCOPE, org_domain='other.org')
    )
    registry = build_agent_provider_registry(
        SimpleNamespace(use_ai_gateway=True, models_catalog=None, anthropic_api_key=None)
    )

    other = ModelCatalogService(registry, tmp_path).list_models()

    assert other.fetched_at is None
    assert all(entry.canonical for entry in other.entries)
