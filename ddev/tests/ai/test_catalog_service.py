# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from pydantic import ValidationError

from ddev.ai import catalog_service
from ddev.ai.agent.registry import AgentProviderRegistry, build_agent_provider_registry
from ddev.ai.catalog_service import CATALOG_MAX_AGE, CatalogSnapshot, ModelCatalogService, SupportStatus
from ddev.ai.config.models import AgentConfig
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.connections import GatewayConnection
from ddev.utils import dd_auth


def _catalog_registry() -> AgentProviderRegistry:
    return build_agent_provider_registry(
        SimpleNamespace(use_ai_gateway=True, models_catalog=None, anthropic_api_key=None)
    )


def _catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModelCatalogService:
    monkeypatch.setattr(dd_auth, 'find_dd_auth', lambda: '/tools/dd-auth')
    monkeypatch.setattr(dd_auth, 'acquire_datadog_pat', AsyncMock(return_value='test-pat'))
    return ModelCatalogService(_catalog_registry(), tmp_path)


def _mock_gateway(monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx2.Request], httpx2.Response]) -> None:
    monkeypatch.setattr(
        catalog_service, 'GatewayConnection', partial(GatewayConnection, transport=httpx2.MockTransport(handler))
    )


async def test_list_fetches_missing_snapshot_and_reuses_it_while_current(tmp_path, monkeypatch):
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
    refreshed = await catalog.list_models(RunEvents())
    assert refreshed.error is None
    assert 'test-pat' not in next(tmp_path.glob('*.json')).read_text()

    monkeypatch.setattr(dd_auth, 'find_dd_auth', Mock(side_effect=AssertionError('Listing must not invoke dd-auth')))
    cached = await catalog.list_models(RunEvents())
    assert cached.fetched_at == refreshed.fetched_at
    assert cached.age is not None and not cached.stale
    entries = {entry.canonical or entry.wire_id: entry for entry in cached.entries}
    sonnet = entries['claude-sonnet-5']
    assert (sonnet.aliases, sonnet.context_window, sonnet.status) == (('sonnet',), 1_000_000, SupportStatus.SUPPORTED)
    assert entries['claude-sonnet-5-5'].status is SupportStatus.UNAVAILABLE
    unmapped = entries['anthropic/unmapped']
    assert unmapped.status is SupportStatus.UNSUPPORTED
    assert unmapped.canonical is unmapped.protocol is None
    with pytest.raises(ValidationError, match="Unknown model"):
        AgentConfig.model_validate({"model": unmapped.wire_id}, context={"provider_registry": _catalog_registry()})


class InterruptedBody(httpx2.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"data": ['
        raise httpx2.ReadError('test-pat')


@pytest.mark.parametrize(
    ('response', 'message'),
    [
        (httpx2.Response(403, json={'message': 'test-pat'}), 'denied access (HTTP 403)'),
        (httpx2.Response(200, json={'data': {}}), 'invalid model catalog'),
        (httpx2.Response(200, stream=InterruptedBody()), 'catalog connection failed'),
    ],
    ids=['forbidden', 'invalid-catalog', 'interrupted-body'],
)
async def test_failed_refresh_keeps_snapshot_and_reports_safe_error(tmp_path, monkeypatch, response, message):
    catalog = _catalog(tmp_path, monkeypatch)
    replies = iter([httpx2.Response(200, json={'data': [{'id': 'vendor/model'}]}), response])
    _mock_gateway(monkeypatch, lambda _: next(replies))
    original = await catalog.list_models(RunEvents())
    failed = await catalog.list_models(RunEvents(), refresh=True)

    assert failed.error is not None and message in failed.error
    assert 'test-pat' not in failed.error
    cached = await catalog.list_models(RunEvents())
    assert failed.fetched_at == cached.fetched_at == original.fetched_at
    assert failed.entries == cached.entries == original.entries


async def test_offline_listing_does_not_use_other_gateway_orgs_snapshot(tmp_path, monkeypatch):
    catalog = _catalog(tmp_path, monkeypatch)
    _mock_gateway(monkeypatch, lambda _: httpx2.Response(200, json={'data': [{'id': 'vendor/model'}]}))
    assert (await catalog.list_models(RunEvents())).fetched_at is not None
    monkeypatch.setattr(
        catalog_service, 'GATEWAY_CATALOG_SCOPE', replace(catalog_service.GATEWAY_CATALOG_SCOPE, org_domain='other.org')
    )
    _mock_gateway(monkeypatch, lambda _: httpx2.Response(403))

    other = await ModelCatalogService(_catalog_registry(), tmp_path).list_models(RunEvents())

    assert other.fetched_at is None
    assert other.error is not None
    assert all(entry.canonical for entry in other.entries)


@pytest.mark.parametrize("refresh", [False, True], ids=["stale", "forced"])
async def test_refresh_replaces_the_snapshot_after_success(tmp_path, monkeypatch, refresh):
    catalog = _catalog(tmp_path, monkeypatch)
    age = timedelta(hours=1) if refresh else CATALOG_MAX_AGE + timedelta(minutes=1)
    snapshot = CatalogSnapshot(fetched_at=datetime.now(UTC) - age, ids=("vendor/old",))
    next_path = catalog_service.GATEWAY_CATALOG_SCOPE.cache_path(tmp_path)
    next_path.write_text(snapshot.model_dump_json())
    _mock_gateway(monkeypatch, lambda _: httpx2.Response(200, json={"data": [{"id": "vendor/current"}]}))

    listing = await catalog.list_models(RunEvents(), refresh=refresh)

    assert listing.age is not None and not listing.stale
    assert [entry.wire_id for entry in listing.entries if entry.canonical is None] == ["vendor/current"]
    assert CatalogSnapshot.model_validate_json(next_path.read_bytes()).ids == ("vendor/current",)
