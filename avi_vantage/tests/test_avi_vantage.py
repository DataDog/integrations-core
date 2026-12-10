# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from copy import deepcopy

import pytest

from datadog_checks.avi_vantage import AviVantageCheck
from datadog_checks.base.stubs.http import RecordedRequest
from datadog_checks.dev.utils import get_metadata_metrics

from .conftest import (
    ADMIN_TENANT_METRICS_FOLDER,
    MULTIPLE_TENANTS_METRICS_FOLDER,
    NO_TENANT_METRICS_FOLDER,
    UNIT_CONTROLLER_URL,
)

LOGIN_URL = f'{UNIT_CONTROLLER_URL}/login'
LOGOUT_URL = f'{UNIT_CONTROLLER_URL}/logout'


@pytest.mark.unit
def test_check(mock_client, get_expected_metrics, aggregator, unit_instance, dd_run_check):
    check = AviVantageCheck('avi_vantage', {}, [unit_instance])
    dd_run_check(check)
    aggregator.assert_service_check("avi_vantage.can_connect", AviVantageCheck.OK)
    for metric in get_expected_metrics(NO_TENANT_METRICS_FOLDER):
        aggregator.assert_metric(metric['name'], metric['value'], metric['tags'], metric_type=metric['type'])
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())


@pytest.mark.unit
def test_check_with_default_tenants(mock_client, get_expected_metrics, aggregator, unit_instance, dd_run_check):
    check = AviVantageCheck('avi_vantage', {}, [unit_instance])
    dd_run_check(check)
    aggregator.assert_service_check("avi_vantage.can_connect", AviVantageCheck.OK)
    for metric in get_expected_metrics(NO_TENANT_METRICS_FOLDER):
        aggregator.assert_metric(metric['name'], metric['value'], metric['tags'], metric_type=metric['type'])
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())


@pytest.mark.unit
def test_check_with_empty_tenant_name(mock_client, get_expected_metrics, aggregator, unit_instance, dd_run_check):
    instance = deepcopy(unit_instance)
    instance["tenants"] = [""]
    check = AviVantageCheck('avi_vantage', {}, [instance])
    dd_run_check(check)
    aggregator.assert_service_check("avi_vantage.can_connect", AviVantageCheck.OK)
    for metric in get_expected_metrics(NO_TENANT_METRICS_FOLDER):
        aggregator.assert_metric(metric['name'], metric['value'], metric['tags'], metric_type=metric['type'])
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())


@pytest.mark.unit
def test_check_with_tenant_admin(mock_client, get_expected_metrics, aggregator, unit_instance, dd_run_check):
    instance = deepcopy(unit_instance)
    instance["tenants"] = ["admin"]
    check = AviVantageCheck('avi_vantage', {}, [instance])
    dd_run_check(check)
    aggregator.assert_service_check("avi_vantage.can_connect", AviVantageCheck.OK)
    for metric in get_expected_metrics(ADMIN_TENANT_METRICS_FOLDER):
        aggregator.assert_metric(metric['name'], metric['value'], metric['tags'], metric_type=metric['type'])
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())


@pytest.mark.unit
def test_check_with_multiple_tenant(mock_client, get_expected_metrics, aggregator, unit_instance, dd_run_check):
    instance = deepcopy(unit_instance)
    instance["tenants"] = ["admin", "tenant_a", "tenant_b"]
    check = AviVantageCheck('avi_vantage', {}, [instance])
    dd_run_check(check)
    aggregator.assert_service_check("avi_vantage.can_connect", AviVantageCheck.OK)
    for metric in get_expected_metrics(MULTIPLE_TENANTS_METRICS_FOLDER):
        aggregator.assert_metric(metric['name'], metric['value'], metric['tags'], metric_type=metric['type'])
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())


@pytest.fixture
def session_check(mock_client, fake_http, fake_http_response, unit_instance):
    fake_http_response(LOGOUT_URL, method='POST')
    check = AviVantageCheck('avi_vantage', {}, [unit_instance])
    http = check.http
    # The fake records the persistence setting but doesn't apply it to the client.
    assert fake_http.created_clients[-1].instance.get('persist_connections') is True
    http.persist_connections = True
    return check


def _logout_requests(check: AviVantageCheck) -> list[RecordedRequest]:
    return [request for request in check.http.requests if request.url == LOGOUT_URL]


@pytest.mark.unit
def test_logout_sends_csrf_token_from_login(session_check, fake_http_response, dd_run_check):
    fake_http_response(LOGIN_URL, method='POST', json_data={'results': []}, cookies={'csrftoken': 'token'})

    dd_run_check(session_check)

    assert _logout_requests(session_check) == [
        RecordedRequest(
            method='POST',
            url=LOGOUT_URL,
            options={'extra_headers': {'X-CSRFToken': 'token', 'Referer': UNIT_CONTROLLER_URL}},
        )
    ]


@pytest.mark.unit
def test_login_drops_cookies_from_previous_run(session_check, fake_http_response, dd_run_check):
    fake_http_response(LOGIN_URL, method='POST', json_data={'results': []}, cookies={'csrftoken': 'stale'}, once=True)
    fake_http_response(LOGIN_URL, method='POST', json_data={'results': []})

    dd_run_check(session_check)
    dd_run_check(session_check)

    assert len(_logout_requests(session_check)) == 1


@pytest.mark.integration
def test_integration(
    dd_environment, get_expected_metrics, aggregator, integration_instance, dd_run_check, datadog_agent
):
    check = AviVantageCheck('avi_vantage', {}, [integration_instance])
    check.check_id = 'test:123'
    dd_run_check(check)
    aggregator.assert_service_check("avi_vantage.can_connect", AviVantageCheck.OK)
    for metric in get_expected_metrics(NO_TENANT_METRICS_FOLDER, endpoint='http://localhost:5000/'):
        aggregator.assert_metric(metric['name'], metric['value'], metric['tags'], metric_type=metric['type'])
    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())
    version_metadata = {
        'version.major': '20',
        'version.minor': '1',
        'version.patch': '5',
        'version.raw': '20.1.5',
        'version.scheme': 'semver',
    }
    datadog_agent.assert_metadata('test:123', version_metadata)


@pytest.mark.e2e
def test_e2e(dd_agent_check, integration_instance, get_expected_metrics):
    aggregator = dd_agent_check(integration_instance)

    aggregator.assert_service_check("avi_vantage.can_connect", AviVantageCheck.OK)
    for metric in get_expected_metrics(NO_TENANT_METRICS_FOLDER, endpoint='http://localhost:5000/'):
        aggregator.assert_metric(metric['name'], metric['value'], metric['tags'], metric_type=metric['type'])

    aggregator.assert_all_metrics_covered()
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())
