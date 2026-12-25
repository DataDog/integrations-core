# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from copy import deepcopy
from unittest.mock import patch

import pytest

from datadog_checks.base.utils.http_exceptions import HTTPClientSSLError
from datadog_checks.tenable_security_center import TenableSecurityCenterCheck
from datadog_checks.tenable_security_center.check import (
    FINDING_PATHS,
    PLUGIN_TEXT_LIMIT,
    calculate_window_days,
    finding_key,
)


def make_check(instance):
    check = TenableSecurityCenterCheck('tenable_security_center', {}, [instance])
    check.load_configuration_models()
    return check


@pytest.mark.parametrize(
    'now,checkpoint,lookback,overlap,expected',
    [
        (100, None, 30, 2, 30),
        (86400 * 10, 86400 * 9, 30, 2, 3),
        (86400 * 10 + 1, 86400 * 9, 30, 2, 4),
        (86400 * 100, 0, 30, 2, 30),
    ],
)
def test_window_days(now, checkpoint, lookback, overlap, expected):
    """The incremental query covers rounded-up days plus overlap without exceeding lookback."""
    assert calculate_window_days(now, checkpoint, lookback, overlap) == expected


def test_finding_key_uses_uuid_and_documented_fallback(finding):
    """Universal and non-universal repository rows remain stable and collision-resistant."""
    assert finding_key('sc.example.com', finding) == 'sc.example.com|1|vuln-uuid'

    finding['vulnUUID'] = ''
    assert finding_key('sc.example.com', finding) == ('sc.example.com|1|192.0.2.10|host.example.com|19506|443|TCP')


def test_analysis_payload_has_repository_plugin_and_day_window(instance):
    """Each query carries the single-repository filter required by the SC API."""
    check = make_check(instance)
    payload = check._analysis_payload('patched', 'compliance', 12, 7, 1000)

    assert payload['sourceType'] == 'patched'
    assert payload['query']['startOffset'] == 1000
    assert payload['query']['endOffset'] == 1002
    assert payload['query']['filters'] == [
        {'filterName': 'lastMitigated', 'operator': '=', 'value': '0:7'},
        {'filterName': 'severity', 'operator': '=', 'value': '1,2,3,4'},
        {'filterName': 'pluginType', 'operator': '=', 'value': 'compliance'},
        {'filterName': 'repository', 'operator': '=', 'value': {'id': 12}},
    ]


def test_one_query_per_repository_and_plugin_type(instance, monkeypatch):
    """Collection does not combine repository IDs into the undocumented repositoryIDs filter."""
    instance.update({'repositories': [1, 2], 'plugin_types': ['active', 'passive']})
    check = make_check(instance)
    payloads = []

    def request(method, path, tags, **kwargs):
        payloads.append(kwargs['json'])
        return {'response': {'results': [], 'returnedRecords': '0', 'totalRecords': '0'}}

    monkeypatch.setattr(check, '_request_json', request)
    rows, capped = check._collect_findings(5, 'sc.example.com', [])

    assert rows == {}
    assert capped is False
    assert len(payloads) == 4
    repository_values = [
        next(f['value']['id'] for f in payload['query']['filters'] if f['filterName'] == 'repository')
        for payload in payloads
    ]
    assert repository_values == [1, 1, 2, 2]


def test_paging_dedupes_on_key_and_keeps_newest(instance, finding, monkeypatch):
    """Duplicate pages submit only the newest observable version of a finding."""
    instance['page_size'] = 1
    check = make_check(instance)
    older = deepcopy(finding)
    newer = deepcopy(finding)
    newer['lastSeen'] = '1700003000'
    responses = iter(
        [
            {'response': {'results': [older], 'returnedRecords': '1', 'totalRecords': '2'}},
            {'response': {'results': [newer], 'returnedRecords': '1', 'totalRecords': '2'}},
        ]
    )
    monkeypatch.setattr(check, '_request_json', lambda *args, **kwargs: next(responses))

    rows, capped = check._collect_findings(3, 'sc.example.com', [])

    assert capped is False
    assert len(rows) == 1
    assert next(iter(rows.values()))[0]['lastSeen'] == '1700003000'


def test_late_imported_finding_is_submitted(instance, finding):
    """An old lastSeen value is not filtered after SC returns a late-imported row."""
    check = make_check(instance)
    finding['lastSeen'] = '1'
    finding['sc_host'] = 'sc.example.com'
    finding['source_type'] = 'cumulative'
    rows = {finding_key('sc.example.com', finding): (finding, 'cumulative')}

    with patch.object(check, 'submit_generic_resource') as submit:
        check._submit_findings(rows, ['sc_host:sc.example.com'])

    assert submit.call_count == 1
    assert submit.call_args.kwargs['seen_at'] == 1


def test_skip_unchanged_and_patched_rows_reuse_key(instance, finding):
    """Overlap resends are suppressed while patched state uses the open finding's key."""
    check = make_check(instance)
    finding['sc_host'] = 'sc.example.com'
    finding['source_type'] = 'cumulative'
    key = finding_key('sc.example.com', finding)

    with patch.object(check, 'submit_generic_resource') as submit:
        check._submit_findings({key: (deepcopy(finding), 'cumulative')}, [])
        check._submit_findings({key: (deepcopy(finding), 'cumulative')}, [])
        patched = deepcopy(finding)
        patched['hasBeenMitigated'] = '1'
        check._submit_findings({finding_key('sc.example.com', patched): (patched, 'patched')}, [])

    assert submit.call_count == 2
    assert submit.call_args.kwargs['key'] == key
    assert submit.call_args.kwargs['seen_at'] == 1700002000


def test_full_resync_refreshes_expiry_for_unchanged_findings(instance, finding):
    """A daily full refresh resubmits unchanged rows so their expiration remains in the future."""
    check = make_check(instance)
    finding['sc_host'] = 'sc.example.com'
    finding['source_type'] = 'cumulative'
    key = finding_key('sc.example.com', finding)

    with patch.object(check, 'submit_generic_resource') as submit:
        check._submit_findings({key: (deepcopy(finding), 'cumulative')}, [])
        check._submit_findings({key: (deepcopy(finding), 'cumulative')}, [], refresh_unchanged=True)

    assert submit.call_count == 2


def test_allow_list_contains_only_leaf_paths():
    """Raw upstream objects are never admitted wholesale to genresources."""
    assert 'family' not in FINDING_PATHS
    assert 'severity' not in FINDING_PATHS
    assert 'repository' not in FINDING_PATHS
    assert all(path and not path.endswith('.') for path in FINDING_PATHS)


def test_plugin_text_is_optional_and_truncated(instance, finding):
    """Large plugin output cannot approach the generic-resource payload limit."""
    instance['include_plugin_output'] = True
    check = make_check(instance)
    finding['pluginText'] = 'x' * (PLUGIN_TEXT_LIMIT + 10)
    finding['sc_host'] = 'sc.example.com'
    finding['source_type'] = 'cumulative'
    key = finding_key('sc.example.com', finding)

    with patch.object(check, 'submit_generic_resource') as submit:
        check._submit_findings({key: (finding, 'cumulative')}, [])

    assert len(submit.call_args.kwargs['fields']['pluginText']) == PLUGIN_TEXT_LIMIT
    assert 'pluginText' in submit.call_args.kwargs['include']['paths']


def test_cap_stops_collection_and_prevents_checkpoint(instance, finding, dd_run_check, monkeypatch):
    """A capped run submits its partial batch but leaves the successful-run checkpoint unchanged."""
    instance['max_findings_per_run'] = 1
    check = make_check(instance)
    responses = iter(
        [
            {'response': {'version': '6.5.0'}},
            {'response': {'results': [finding], 'returnedRecords': '1', 'totalRecords': '2'}},
        ]
    )
    monkeypatch.setattr(check, '_request_json', lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(check, 'read_persistent_cache', lambda key: None)

    with (
        patch.object(check, 'write_persistent_cache') as write_cache,
        patch.object(check, 'submit_generic_resource'),
    ):
        dd_run_check(check)

    write_cache.assert_not_called()


def test_cap_progresses_past_unchanged_findings(instance, finding, monkeypatch):
    """The cap applies to pending submissions so repeated runs can progress through a large window."""
    instance.update({'page_size': 2, 'max_findings_per_run': 1})
    check = make_check(instance)
    first = deepcopy(finding)
    second = deepcopy(finding)
    second['vulnUUID'] = 'another-vuln'
    first_key = finding_key('sc.example.com', first)
    check._remember_submission(first_key, check._submission_token(first))
    monkeypatch.setattr(
        check,
        '_request_json',
        lambda *args, **kwargs: {'response': {'results': [first, second], 'returnedRecords': '2', 'totalRecords': '2'}},
    )

    rows, capped = check._collect_findings(3, 'sc.example.com', [])

    assert capped is True
    assert list(rows) == [finding_key('sc.example.com', second)]


def test_checkpoint_moves_only_after_every_page_succeeds(instance, finding, dd_run_check, monkeypatch):
    """A failed later page keeps the checkpoint so the next run repeats the overlap window."""
    instance['page_size'] = 1
    check = make_check(instance)
    responses = iter(
        [
            {'response': {'version': '6.5.0'}},
            {'response': {'results': [finding], 'returnedRecords': '1', 'totalRecords': '2'}},
            HTTPClientSSLError('certificate verify failed'),
        ]
    )

    def request(*args, **kwargs):
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(check, '_request_json', request)
    monkeypatch.setattr(check, 'read_persistent_cache', lambda key: None)

    with patch.object(check, 'write_persistent_cache') as write_cache:
        dd_run_check(check)

    write_cache.assert_not_called()


@pytest.mark.parametrize(
    'status_code,message',
    [
        (
            401,
            'Authentication failed; verify the API keys and enable Allow API Keys in Tenable Security Center.',
        ),
        (
            400,
            'Tenable Security Center rejected the request; verify the API user has repository permissions.',
        ),
    ],
)
def test_auth_and_permission_errors_report_critical(
    status_code, message, instance, fake_http_response, aggregator, dd_run_check
):
    """SC authentication and permission failures produce actionable connection health."""
    fake_http_response(
        'https://tenable-sc.example.com/rest/system',
        status_code=status_code,
        json_data={'error_msg': 'denied'},
    )
    check = make_check(instance)

    dd_run_check(check)

    aggregator.assert_service_check(
        'tenable_sc.can_connect',
        check.CRITICAL,
        tags=['sc_host:tenable-sc.example.com'],
        message=message,
    )


def test_request_uses_api_key_header_without_logging_keys(instance, fake_http_response, fake_http):
    """Credentials are sent only through SC's x-apikey request header."""
    fake_http_response('https://tenable-sc.example.com/rest/system', json_data={'response': {'version': '6.5.0'}})
    check = make_check(instance)

    check._check_version([])

    assert fake_http.requests[0].options['headers']['x-apikey'] == ('accesskey=access-key; secretkey=secret-key;')
