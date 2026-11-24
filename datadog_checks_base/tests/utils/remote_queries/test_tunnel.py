# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

"""The Agent Magic Tunnel wire and its adapter onto the Private Action Runner contract.

The wire fixtures are the exact bytes the Agent's tunnel path hands to a check's
`remote_query` (`pkg/collector/remotequeries` `integrationRequest`): the tunnel's operations are
`resolve` and `execute`, its delivery has no crawl ID, and its answer is strictly parsed.
"""

import json
from collections.abc import Iterator, Mapping
from typing import Any

import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.remote_queries import contract as rq_contract
from datadog_checks.base.utils.remote_queries import events as rq_events
from datadog_checks.base.utils.remote_queries import pages as rq_pages
from datadog_checks.base.utils.remote_queries import tracing as rq_tracing
from datadog_checks.base.utils.remote_queries import tunnel as rq_tunnel

from .helpers import make_tracing

TASK_ID = '603f58a7-04cf-4ffe-860b-3885457f885c'
UPLOAD_ID = '7c4e2b1a-9f3d-4c8e-b6a5-1d2f3e4a5b6c'
CRAWL_ID = '383d34aa-0766-472f-9e27-9190d9a52ab6'
BASE_URL = 'https://api.datad0g.com/api/unstable/its-agent-intake'


def tunnel_limits(**extra):
    limits = {
        'maxFileBytes': 16777216,
        'maxResultBytes': 107374182400,
        'maxRowBytes': 16777216,
        'maxColumns': 1024,
        'maxSchemaBytes': 1048576,
        'maxPages': 1280,
        'timeoutMs': 3000000,
    }
    limits.update(extra)
    return limits


def tunnel_execute(**extra):
    """The Agent's execute input for a tuple target; no crawl ID, as the tunnel has none."""
    request = {
        'operation': 'execute',
        'target': {'host': 'localhost', 'port': 48123, 'dbname': 'datadog_test_mt_h'},
        'query': 'SELECT currentDatabase() AS current_db',
        'includeSchema': False,
        'resultDelivery': {'taskId': TASK_ID, 'uploadId': UPLOAD_ID, 'baseUrl': BASE_URL, 'limits': tunnel_limits()},
    }
    request.update(extra)
    return request


def tunnel_resolve(**target):
    return {
        'operation': 'resolve',
        'target': target or {'host': 'localhost', 'port': 48123, 'dbname': 'datadog_test_mt_h'},
    }


def ap_request():
    """The Private Action Runner execute request, with its run ID."""
    return {
        'operation': 'produce_json_pages',
        'target': {'host': 'localhost', 'port': 48123, 'dbname': 'datadog_test_mt_h'},
        'query': 'SELECT 1',
        'resultDelivery': {
            'runId': CRAWL_ID,
            'taskId': TASK_ID,
            'uploadId': UPLOAD_ID,
            'baseUrl': BASE_URL,
            'limits': tunnel_limits(),
        },
    }


class RecordingHandler:
    """A handler that records what it is handed and yields a configured event stream."""

    def __init__(self, events=None):
        self.events = events
        self.resolved = None
        self.executed = None
        self.started_at = None
        self.closed = False

    def resolve(self, request: Mapping[str, Any]) -> Iterator[rq_contract.RemoteQueryEvent]:
        self.resolved = request
        yield from (
            self.events
            if self.events is not None
            else [rq_contract.RemoteQueryEvent('final', {'status': 'MATCHED', 'match': {}})]
        )

    def execute(self, request: Any, started_at: float) -> Iterator[rq_contract.RemoteQueryEvent]:
        self.executed = request
        self.started_at = started_at
        try:
            yield from (
                self.events
                if self.events is not None
                else [
                    rq_contract.RemoteQueryEvent('metadata', {'status': 'STARTED'}),
                    rq_contract.RemoteQueryEvent('final', {'status': 'SUCCEEDED'}),
                ]
            )
        finally:
            self.closed = True


def run(handler, request):
    return rq_tunnel.run_tunnel_remote_query(handler, json.dumps(request) if not isinstance(request, str) else request)


def test_execute_reaches_the_handler_as_a_tunnel_request_with_no_run_id():
    handler = RecordingHandler()

    answer = run(handler, tunnel_execute())

    assert answer == '{"status":"SUCCEEDED"}'
    request = handler.executed
    assert isinstance(request, rq_contract.RemoteQueryTunnelRequest)
    assert request.operation == 'produce_json_pages'
    assert request.query == 'SELECT currentDatabase() AS current_db'
    assert (request.target.host, request.target.port, request.target.dbname) == (
        'localhost',
        48123,
        'datadog_test_mt_h',
    )
    delivery = request.result_delivery
    # The upload ID identifies the upload session; it is never relabeled as the crawl ID.
    assert delivery.run_id is None
    assert (delivery.task_id, delivery.upload_id, delivery.base_url) == (TASK_ID, UPLOAD_ID, BASE_URL)
    assert delivery.limits.timeout_ms == 3000000
    assert handler.started_at is not None
    assert handler.closed


def test_execute_with_the_agent_crawl_id_keeps_it_as_the_run_id():
    request = tunnel_execute()
    request['resultDelivery']['crawlId'] = CRAWL_ID
    handler = RecordingHandler()

    assert run(handler, request) == '{"status":"SUCCEEDED"}'

    assert handler.executed.result_delivery.run_id == CRAWL_ID


def test_trace_context_is_carried_to_the_handler():
    request = tunnel_execute(traceContext={'traceId': '123', 'parentId': '456', 'samplingPriority': 1})
    handler = RecordingHandler()

    run(handler, request)

    assert handler.executed.trace_context.trace_headers()['x-datadog-trace-id'] == '123'


def test_resolve_reaches_the_handler_as_the_strict_resolve_target_request():
    handler = RecordingHandler()

    answer = run(handler, tunnel_resolve())

    assert answer == '{"status":"MATCHED"}'
    assert handler.resolved == {
        'operation': 'resolve_target',
        'target': {'host': 'localhost', 'port': 48123, 'dbname': 'datadog_test_mt_h'},
    }
    assert handler.executed is None


@pytest.mark.parametrize(
    'request_json',
    [
        # Not JSON, or not an object.
        '{',
        '[]',
        'null',
        '"execute"',
        # The Private Action Runner vocabulary is not the tunnel's.
        json.dumps({**tunnel_execute(), 'operation': 'produce_json_pages'}),
        json.dumps({**tunnel_resolve(), 'operation': 'resolve_target'}),
        json.dumps({**tunnel_execute(), 'operation': 'unknown'}),
        # The Private Action Runner run ID has no place on the tunnel wire.
        json.dumps({**tunnel_execute(), 'resultDelivery': ap_request()['resultDelivery']}),
        # Unknown fields, at every level.
        json.dumps({**tunnel_execute(), 'integration': 'clickhouse'}),
        json.dumps({**tunnel_execute(), 'resultDelivery': {**tunnel_execute()['resultDelivery'], 'uploadUrl': 'x'}}),
        json.dumps({**tunnel_execute(), 'target': {'host': 'h', 'port': 1, 'dbname': 'd', 'user': 'u'}}),
        # Missing fields.
        json.dumps({k: v for k, v in tunnel_execute().items() if k != 'includeSchema'}),
        json.dumps({k: v for k, v in tunnel_execute().items() if k != 'query'}),
        json.dumps({**tunnel_execute(), 'resultDelivery': {'taskId': TASK_ID, 'uploadId': UPLOAD_ID}}),
        # The worker's wall must arrive; the delivery model must not default it.
        json.dumps(
            {
                **tunnel_execute(),
                'resultDelivery': {
                    **tunnel_execute()['resultDelivery'],
                    'limits': {k: v for k, v in tunnel_limits().items() if k != 'timeoutMs'},
                },
            }
        ),
        # Wrong types and values.
        json.dumps({**tunnel_execute(), 'includeSchema': 'false'}),
        json.dumps({**tunnel_execute(), 'query': ''}),
        json.dumps({**tunnel_execute(), 'resultDelivery': {**tunnel_execute()['resultDelivery'], 'crawlId': 'run-1'}}),
        json.dumps(
            {
                **tunnel_execute(),
                'resultDelivery': {**tunnel_execute()['resultDelivery'], 'limits': tunnel_limits(maxPages=0)},
            }
        ),
        # Duplicate keys are ambiguous.
        '{"operation":"execute","operation":"resolve","target":{"database_instance":"x"}}',
    ],
)
def test_invalid_requests_fail_before_the_handler_with_fixed_text(request_json):
    handler = RecordingHandler()

    answer = json.loads(rq_tunnel.run_tunnel_remote_query(handler, request_json))

    assert answer['status'] == 'FAILED'
    assert answer['error']['code'] == 'invalid_request'
    assert answer['error']['message']
    assert set(answer) == {'status', 'error'}
    assert set(answer['error']) == {'code', 'message'}
    assert handler.executed is None
    assert handler.resolved is None


def test_invalid_request_message_never_echoes_input():
    request = tunnel_execute(password='SECRET_DO_NOT_LOG')

    answer = rq_tunnel.run_tunnel_remote_query(RecordingHandler(), json.dumps(request))

    assert 'SECRET_DO_NOT_LOG' not in answer
    assert 'password' in answer


def test_handler_failure_is_answered_with_code_and_message_only():
    events = [
        rq_contract.RemoteQueryEvent('metadata', {'status': 'STARTED'}),
        rq_events.failed_event(
            'target_not_found', 'No loaded ClickHouse integration instance matched target selector.'
        ),
    ]

    answer = json.loads(run(RecordingHandler(events), tunnel_execute()))

    assert answer == {
        'status': 'FAILED',
        'error': {
            'code': 'target_not_found',
            'message': 'No loaded ClickHouse integration instance matched target selector.',
        },
    }


def test_retryable_flag_and_stats_do_not_reach_the_agent():
    events = [
        rq_events.failed_event('timeout', 'Remote query exceeded timeoutMs.', retryable=True, stats={'rowsEmitted': 3})
    ]

    answer = json.loads(run(RecordingHandler(events), tunnel_execute()))

    assert answer == {'status': 'FAILED', 'error': {'code': 'timeout', 'message': 'Remote query exceeded timeoutMs.'}}


def test_resolve_miss_is_a_failed_answer_with_the_target_not_found_code():
    events = [rq_events.failed_event('target_not_found', 'No loaded ClickHouse integration instance matched.')]

    answer = json.loads(run(RecordingHandler(events), tunnel_resolve()))

    assert answer['status'] == 'FAILED'
    assert answer['error']['code'] == 'target_not_found'


@pytest.mark.parametrize(
    'events',
    [
        [],
        [rq_contract.RemoteQueryEvent('metadata', {'status': 'STARTED'})],
        [rq_contract.RemoteQueryEvent('final', {'status': 'MATCHED'})],
    ],
)
def test_an_execute_stream_without_a_success_final_is_never_a_success(events):
    answer = json.loads(run(RecordingHandler(events), tunnel_execute()))

    assert answer['status'] == 'FAILED'
    assert answer['error']['code'] == 'internal_error'


def test_an_unexpected_handler_exception_is_a_fixed_text_failure():
    class Exploding(RecordingHandler):
        def execute(self, request, started_at):
            raise RuntimeError('secret SQL and credentials must not escape')
            yield  # pragma: no cover

    answer = run(Exploding(), tunnel_execute())

    assert 'secret' not in answer
    assert json.loads(answer)['error']['code'] == 'internal_error'


def test_a_check_without_a_handler_answers_unsupported_operation():
    answer = json.loads(run(None, tunnel_execute()))

    assert answer['error']['code'] == 'unsupported_operation'


class TunnelCheck(AgentCheck):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.handler = RecordingHandler()

    def get_remote_query_handler(self):
        return self.handler

    def remote_query(self, request):
        return self.run_tunnel_remote_query(request)


def test_check_entry_point_runs_the_adapter():
    check = TunnelCheck('tunnel', {}, [{}])

    assert check.remote_query(json.dumps(tunnel_execute())) == '{"status":"SUCCEEDED"}'


def test_plain_checks_do_not_expose_the_agent_capability_gate():
    # The Agent treats a callable `remote_query` as the capability: it must exist only where an
    # integration deliberately delegates to the tunnel adapter.
    assert not hasattr(AgentCheck('plain', {}, [{}]), 'remote_query')


def test_lifecycle_managed_check_refuses_a_tunnel_call_after_cancel():
    class LifecycleCheck(TunnelCheck):
        _lifecycle_managed = True

    check = LifecycleCheck('tunnel', {}, [{}])
    check.cancel()

    answer = json.loads(check.remote_query(json.dumps(tunnel_execute())))

    assert answer['error']['code'] == 'cancelled'
    assert check.handler.executed is None


# Private Action Runner regressions: the tunnel path must not weaken the AP request contract.


def test_ap_request_still_requires_the_run_id():
    request = ap_request()
    del request['resultDelivery']['runId']

    with pytest.raises(rq_contract.RemoteQueryFailure) as error:
        rq_events.validate_request(request)

    assert error.value.code == 'invalid_request'
    assert 'resultDelivery.runId' in error.value.message


def test_ap_request_with_a_run_id_validates_as_the_ap_request():
    parsed = rq_events.validate_request(ap_request())

    assert type(parsed) is rq_contract.RemoteQueryRequest
    assert parsed.result_delivery.run_id == CRAWL_ID


def test_ap_request_rejects_the_tunnel_crawl_id_spelling():
    request = ap_request()
    request['resultDelivery']['crawlId'] = request['resultDelivery'].pop('runId')

    with pytest.raises(rq_contract.RemoteQueryFailure):
        rq_events.validate_request(request)


def test_a_raw_tunnel_shaped_mapping_is_not_accepted_by_the_handlers_validation():
    # Only an instance the tunnel adapter built skips the AP validation; no mapping can.
    with pytest.raises(rq_contract.RemoteQueryFailure):
        rq_events.validate_request({**tunnel_execute(), 'operation': 'produce_json_pages'})


def test_a_run_without_a_crawl_id_sizes_pages_for_the_longest_crawl_id_intake_accepts():
    kwargs = {'task_id': TASK_ID, 'record_offset': 0, 'agent_hostname': 'rq-mt-agent-h', 'schema_json': None}

    without = rq_pages.page_prefix(run_id=None, **kwargs)
    longest = rq_pages.page_prefix(run_id='x' * 128, **kwargs)
    uuid_sized = rq_pages.page_prefix(run_id=CRAWL_ID, **kwargs)

    assert len(without) == len(longest)
    assert len(without) > len(uuid_sized)
    # The stand-in is a sizing bound only, never the upload ID or a crawl ID the page carries.
    assert UPLOAD_ID.encode() not in without


def test_root_span_of_a_run_without_a_crawl_id_tags_no_run_id_and_never_the_sizing_placeholder():
    delivery = rq_contract.RemoteQueryTunnelDelivery.model_validate(tunnel_execute()['resultDelivery'])
    tracing, tracer = make_tracing()

    tracing.open_root(delivery)
    tracing.succeed(rq_contract.RemoteQueryRunStats())
    tracing.close()

    [root] = tracer.spans
    assert rq_tracing.REMOTE_QUERY_SPAN_RUN_ID_TAG not in root.tags
    assert root.tags[rq_tracing.REMOTE_QUERY_SPAN_UPLOAD_ID_TAG] == UPLOAD_ID
    assert rq_contract.REMOTE_QUERY_ABSENT_CRAWL_ID_SIZING_PLACEHOLDER not in str(root.tags)
