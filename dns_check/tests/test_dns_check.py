# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)

import socket

import mock
import pytest
from dns.resolver import NXDOMAIN, Resolver, Timeout

from datadog_checks.dns_check import DNSCheck

from . import common
from .mocks import MockTime, nxdomain_query_mock, success_query_mock

RESULTS_TIMEOUT = 10


@mock.patch('datadog_checks.dns_check.dns_check.get_precise_time', side_effect=MockTime.time)
@mock.patch.object(Resolver, 'query', side_effect=success_query_mock)
@pytest.mark.parametrize(
    'instance, tags',
    [
        (
            common.CONFIG_SUCCESS['instances'][0],
            ['instance:success', 'resolved_hostname:www.example.org', 'nameserver:127.0.0.1', 'record_type:A'],
        ),
        (
            common.CONFIG_SUCCESS['instances'][1],
            ['instance:cname', 'resolved_hostname:www.example.org', 'nameserver:127.0.0.1', 'record_type:CNAME'],
        ),
        (
            common.CONFIG_SUCCESS['instances'][2],
            [
                'instance:check_response_ip',
                'resolved_hostname:www.example.org',
                'nameserver:127.0.0.1',
                'record_type:A',
                'resolved_as:127.0.0.2',
            ],
        ),
        (
            common.CONFIG_SUCCESS['instances'][3],
            [
                'instance:check_response_multiple_ips',
                'resolved_hostname:my.example.org',
                'nameserver:127.0.0.1',
                'record_type:A',
                'resolved_as:127.0.0.2,127.0.0.3,127.0.0.4',
            ],
        ),
        (
            common.CONFIG_SUCCESS['instances'][4],
            [
                'instance:check_response_CNAME',
                'resolved_hostname:www.example.org',
                'nameserver:127.0.0.1',
                'record_type:CNAME',
                'resolved_as:alias.example.org',
            ],
        ),
    ],
)
def test_success(mocked_query, mocked_time, aggregator, instance, tags):
    integration = DNSCheck('dns_check', {}, [instance])

    integration.check({})
    aggregator.assert_service_check(DNSCheck.SERVICE_CHECK_NAME, status=DNSCheck.OK, tags=tags, count=1)
    aggregator.assert_metric('dns.response_time', tags=tags, count=1, value=1)
    aggregator.assert_metric('dns.can_connect', tags=tags, count=1, value=1)
    aggregator.assert_metric('dns.cant_connect', tags=tags, count=1, value=0)

    # Assert coverage for this check on this instance
    aggregator.assert_all_metrics_covered()


@mock.patch('datadog_checks.dns_check.dns_check.get_precise_time', side_effect=MockTime.time)
@mock.patch.object(Resolver, 'query', side_effect=nxdomain_query_mock)
def test_success_nxdomain(mocked_query, mocked_time, aggregator):
    integration = DNSCheck('dns_check', {}, [common.CONFIG_SUCCESS_NXDOMAIN])
    integration.check(common.CONFIG_SUCCESS_NXDOMAIN)

    tags = ['instance:nxdomain', 'nameserver:127.0.0.1', 'resolved_hostname:www.example.org', 'record_type:NXDOMAIN']
    aggregator.assert_service_check(DNSCheck.SERVICE_CHECK_NAME, status=DNSCheck.OK, tags=tags, count=1)
    aggregator.assert_metric('dns.response_time', tags=tags, count=1, value=1)
    aggregator.assert_metric('dns.can_connect', tags=tags, count=1, value=1)
    aggregator.assert_metric('dns.cant_connect', tags=tags, count=1, value=0)

    # Assert coverage for this check on this instance
    aggregator.assert_all_metrics_covered()


@mock.patch('datadog_checks.dns_check.dns_check.get_precise_time', side_effect=MockTime.time)
@mock.patch.object(Resolver, 'query', side_effect=Timeout())
def test_default_timeout(mocked_query, mocked_time, aggregator):
    integration = DNSCheck(
        'dns_check', common.CONFIG_DEFAULT_TIMEOUT['init_config'], common.CONFIG_DEFAULT_TIMEOUT['instances']
    )
    integration.check(common.CONFIG_DEFAULT_TIMEOUT['instances'][0])

    tags = ['instance:default_timeout', 'resolved_hostname:www.example.org', 'nameserver:127.0.0.1', 'record_type:A']
    aggregator.assert_service_check(
        DNSCheck.SERVICE_CHECK_NAME,
        status=DNSCheck.CRITICAL,
        tags=tags,
        count=1,
        message="DNS resolution of www.example.org timed out",
    )
    aggregator.assert_metric('dns.can_connect', tags=tags, count=1, value=0)
    aggregator.assert_metric('dns.cant_connect', tags=tags, count=1, value=1)

    # Assert coverage for this check on this instance
    aggregator.assert_all_metrics_covered()


@mock.patch('datadog_checks.dns_check.dns_check.get_precise_time', side_effect=MockTime.time)
@mock.patch.object(Resolver, 'query', side_effect=Timeout())
def test_instance_timeout(mocked_query, mocked_time, aggregator):
    integration = DNSCheck('dns_check', {}, [common.CONFIG_INSTANCE_TIMEOUT])
    integration.check(common.CONFIG_INSTANCE_TIMEOUT)

    tags = ['instance:instance_timeout', 'resolved_hostname:www.example.org', 'nameserver:127.0.0.1', 'record_type:A']
    aggregator.assert_service_check(
        DNSCheck.SERVICE_CHECK_NAME,
        status=DNSCheck.CRITICAL,
        tags=tags,
        count=1,
        message="DNS resolution of www.example.org timed out",
    )
    aggregator.assert_metric('dns.can_connect', tags=tags, count=1, value=0)
    aggregator.assert_metric('dns.cant_connect', tags=tags, count=1, value=1)

    # Assert coverage for this check on this instance
    aggregator.assert_all_metrics_covered()


@pytest.mark.parametrize(
    'instance, message',
    [
        pytest.param(
            {'name': 'invalid_hostname', 'hostname': 'example'},
            "DNS resolution of example has failed",
            id='invalid hostname',
        ),
        pytest.param(
            {'name': 'invalid_rcrd_type', 'hostname': 'www.example.org', 'record_type': 'FOO'},
            "DNS resolution of www.example.org has failed",
            id='invalid record type',
        ),
        pytest.param(
            {'name': 'valid_domain_for_nxdomain_type', 'hostname': 'example.com', 'record_type': 'NXDOMAIN'},
            "DNS resolution of example.com has failed",
            id='valid domain when NXDOMAIN is expected',
        ),
    ],
)
def test_invalid_config(aggregator, instance, message):
    integration = DNSCheck('dns_check', {}, [instance])
    integration.check(instance)
    aggregator.assert_service_check(DNSCheck.SERVICE_CHECK_NAME, status=DNSCheck.CRITICAL, count=1, message=message)
    aggregator.assert_metric('dns.can_connect', count=1, value=0)
    aggregator.assert_metric('dns.cant_connect', count=1, value=1)
    aggregator.assert_all_metrics_covered()


def _host_answers(*addresses):
    answers = mock.MagicMock()

    def _addresses(family=socket.AF_UNSPEC):
        if family == socket.AF_INET:
            return (a for a in addresses if ':' not in a)
        if family == socket.AF_INET6:
            return (a for a in addresses if ':' in a)
        return iter(addresses)

    answers.addresses.side_effect = _addresses
    return answers


@pytest.mark.parametrize(
    'nameserver, resolved, expected',
    [
        pytest.param('127.0.0.1', None, ['127.0.0.1'], id='ipv4 address'),
        pytest.param('2001:db8::1', None, ['2001:db8::1'], id='ipv6 address'),
        pytest.param('https://dns.example.org/dns-query', None, ['https://dns.example.org/dns-query'], id='doh url'),
        pytest.param(
            'ns.example.org',
            ('2001:db8::1', '192.0.2.1', '192.0.2.1'),
            ['192.0.2.1', '2001:db8::1'],
            id='hostname',
        ),
    ],
)
def test_nameserver_addresses(nameserver, resolved, expected):
    integration = DNSCheck('dns_check', {}, [{'hostname': 'www.example.org', 'nameserver': nameserver, 'timeout': 3}])

    with mock.patch.object(
        Resolver, 'resolve_name', return_value=_host_answers(*resolved) if resolved else None
    ) as resolve_name:
        resolver = integration._get_resolver()

    assert resolver.nameservers == expected
    if resolved is not None:
        resolve_name.assert_called_once_with(nameserver, lifetime=3.0)
    else:
        resolve_name.assert_not_called()


@mock.patch('datadog_checks.dns_check.dns_check.get_precise_time', side_effect=MockTime.time)
@mock.patch.object(Resolver, 'query', side_effect=success_query_mock)
def test_success_nameserver_hostname(mocked_query, mocked_time, aggregator):
    instance = {'name': 'ns_hostname', 'hostname': 'www.example.org', 'nameserver': 'ns.example.org'}
    integration = DNSCheck('dns_check', {}, [instance])

    with mock.patch.object(Resolver, 'resolve_name', return_value=_host_answers('192.0.2.1')):
        integration.check(instance)

    tags = ['instance:ns_hostname', 'resolved_hostname:www.example.org', 'nameserver:ns.example.org', 'record_type:A']
    aggregator.assert_service_check(DNSCheck.SERVICE_CHECK_NAME, status=DNSCheck.OK, tags=tags, count=1)
    aggregator.assert_metric('dns.response_time', tags=tags, count=1, value=1)
    aggregator.assert_metric('dns.can_connect', tags=tags, count=1, value=1)
    aggregator.assert_metric('dns.cant_connect', tags=tags, count=1, value=0)
    aggregator.assert_all_metrics_covered()


@pytest.mark.parametrize(
    'nameserver, resolve_error, expected_prefix',
    [
        pytest.param(
            'ns.example.invalid', NXDOMAIN(), 'Unable to resolve nameserver ns.example.invalid: ', id='unknown'
        ),
        pytest.param('bad..host', None, 'Unable to resolve nameserver bad..host: ', id='malformed'),
        pytest.param(
            'slow.example.org', Timeout(), 'DNS resolution of nameserver slow.example.org timed out', id='timeout'
        ),
    ],
)
@mock.patch.object(Resolver, 'query')
def test_unresolvable_nameserver(mocked_query, aggregator, nameserver, resolve_error, expected_prefix):
    instance = {'name': 'bad_ns', 'hostname': 'www.example.org', 'nameserver': nameserver, 'timeout': 2}
    integration = DNSCheck('dns_check', {}, [instance])

    if resolve_error is None:
        # The malformed name fails parsing in dnspython before any network lookup is attempted.
        integration.check(instance)
    else:
        with mock.patch.object(Resolver, 'resolve_name', side_effect=resolve_error) as resolve_name:
            integration.check(instance)
        resolve_name.assert_called_once_with(nameserver, lifetime=2.0)

    tags = ['instance:bad_ns', 'resolved_hostname:www.example.org', 'nameserver:{}'.format(nameserver), 'record_type:A']
    aggregator.assert_service_check(DNSCheck.SERVICE_CHECK_NAME, status=DNSCheck.CRITICAL, tags=tags, count=1)
    service_check = aggregator.service_checks(DNSCheck.SERVICE_CHECK_NAME)[0]
    assert service_check.message.startswith(expected_prefix)
    aggregator.assert_metric('dns.can_connect', tags=tags, count=1, value=0)
    aggregator.assert_metric('dns.cant_connect', tags=tags, count=1, value=1)
    aggregator.assert_all_metrics_covered()
    mocked_query.assert_not_called()
