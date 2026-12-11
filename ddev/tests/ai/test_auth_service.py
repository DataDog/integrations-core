# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import pytest

from ddev.ai.agent.registry import build_agent_provider_registry
from ddev.ai.auth_service import AuthService
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.connections import DirectConnection, GatewayConnection


def _response(model: str) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            'id': 'msg_test',
            'type': 'message',
            'role': 'assistant',
            'model': model,
            'content': [],
            'stop_reason': 'end_turn',
            'stop_sequence': None,
            'usage': {'input_tokens': 1, 'output_tokens': 1},
        },
    )


async def test_auth_check_probes_each_selected_binding_using_direct_inference_credentials(monkeypatch):
    requested = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.headers['authorization'] == 'Bearer direct-test-key'
        assert 'ml-app-id' not in request.headers
        model = json.loads(request.content)['model']
        requested.append(model)
        return _response(model)

    monkeypatch.setattr(
        'ddev.ai.runtime.preflight.DirectConnection', partial(DirectConnection, transport=httpx2.MockTransport(handle))
    )
    registry = build_agent_provider_registry(
        SimpleNamespace(use_ai_gateway=False, models_catalog=None, anthropic_api_key='direct-test-key')
    )
    service = AuthService(registry)
    agents = service.agents_for_models(('sonnet', 'claude-sonnet-5', 'opus'))

    report = await service.check(agents, RunEvents())

    assert report.error is None
    assert report.route is not None and report.route.effective is Route.DIRECT
    assert requested == ['claude-sonnet-5', 'claude-opus-5-5']
    assert [result.agent for result in report.checks] == list(agents)
    assert report.verified


async def test_standalone_auth_check_probes_a_model_with_a_low_output_limit(monkeypatch, tmp_path):
    catalog = tmp_path / 'catalog.yaml'
    catalog.write_text(
        '''\
models:
  small:
    provider: anthropic
    context_window: 100000
    max_output_tokens: 4096
    bindings:
      direct:
        protocol: anthropic-messages
        model: fixture-small
''',
        encoding='utf-8',
    )

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert body['model'] == 'fixture-small'
        assert body['max_tokens'] == 1
        return _response('fixture-small')

    monkeypatch.setattr(
        'ddev.ai.runtime.preflight.DirectConnection', partial(DirectConnection, transport=httpx2.MockTransport(handle))
    )
    registry = build_agent_provider_registry(
        SimpleNamespace(use_ai_gateway=False, models_catalog=catalog, anthropic_api_key='direct-test-key')
    )
    service = AuthService(registry)

    report = await service.check(service.agents_for_models(('small',)), RunEvents())

    assert report.verified


@pytest.mark.parametrize(
    ('gateway', 'first_status'),
    [(True, 200), (True, 404), (False, 403)],
    ids=['unconfirmed-model', 'missing-model', 'direct-permission-denied'],
)
async def test_auth_check_reports_unverified_models_and_still_checks_remaining_bindings(
    monkeypatch, gateway: bool, first_status: int
):
    prefix = 'anthropic/' if gateway else ''
    sonnet = f'{prefix}claude-sonnet-5'
    requested = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        model = json.loads(request.content)['model']
        requested.append(model)
        if model == sonnet:
            return _response('unexpected-model') if first_status == 200 else httpx2.Response(first_status)
        return _response(model)

    transport = httpx2.MockTransport(handle)
    if gateway:
        monkeypatch.setattr('ddev.utils.dd_auth.find_dd_auth', lambda: '/tools/dd-auth')
        monkeypatch.setattr('ddev.utils.dd_auth.acquire_datadog_pat', AsyncMock(return_value='test-pat'))
        monkeypatch.setattr(
            'ddev.ai.runtime.preflight.GatewayConnection', partial(GatewayConnection, transport=transport)
        )
    else:
        monkeypatch.setattr(
            'ddev.ai.runtime.preflight.DirectConnection', partial(DirectConnection, transport=transport)
        )
    registry = build_agent_provider_registry(
        SimpleNamespace(use_ai_gateway=gateway, models_catalog=None, anthropic_api_key='direct-test-key')
    )
    service = AuthService(registry)
    agents = service.agents_for_models(('sonnet', 'claude-sonnet-5', 'opus'))

    report = await service.check(agents, RunEvents())

    assert not report.verified
    assert report.error is None
    assert requested == [sonnet, f'{prefix}claude-opus-5-5']
    assert [access.agent for access in report.checks if access.check.model_confirmed] == ['opus']
    if first_status != 200:
        assert [(failure.agent, failure.status) for failure in report.failures] == [
            ('sonnet', first_status),
            ('claude-sonnet-5', first_status),
        ]
    else:
        assert [access.agent for access in report.checks if not access.check.model_confirmed] == [
            'sonnet',
            'claude-sonnet-5',
        ]
