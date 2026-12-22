# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)

import mock
import pytest
from dns.resolver import NXDOMAIN, NoAnswer, Resolver, Timeout

from datadog_checks.base import ConfigurationError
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


def _mock_answer(qname, addresses):
    answer = mock.MagicMock()
    answer.qname = qname
    if addresses:
        items = []
        for address in addresses:
            rdata = mock.MagicMock()
            rdata.to_text.return_value = address
            items.append(rdata)
        answer.rrset = items
    else:
        answer.rrset = None
    return answer


@pytest.mark.parametrize(
    'nameserver, expected',
    [
        pytest.param('127.0.0.1', ['127.0.0.1'], id='ipv4 address'),
        pytest.param('2001:db8::1', ['2001:db8::1'], id='ipv6 address'),
        pytest.param('https://dns.example.org/dns-query', ['https://dns.example.org/dns-query'], id='doh url'),
        pytest.param(
            'HTTPS://dns.example.org/dns-query', ['HTTPS://dns.example.org/dns-query'], id='uppercase doh url'
        ),
    ],
)
def test_nameserver_passthrough(nameserver, expected):
    integration = DNSCheck('dns_check', {}, [{'hostname': 'www.example.org', 'nameserver': nameserver, 'timeout': 3}])

    with mock.patch.object(Resolver, 'resolve') as resolve:
        resolver = integration._get_resolver()

    assert resolver.nameservers == expected
    resolve.assert_not_called()


def test_empty_nameserver_uses_system_default():
    integration = DNSCheck('dns_check', {}, [{'hostname': 'www.example.org', 'nameserver': ''}])

    with mock.patch.object(Resolver, 'resolve') as resolve:
        resolver = integration._get_resolver()

    assert resolver.nameservers
    resolve.assert_not_called()


@pytest.mark.parametrize('nameserver', ['http://dns.example.org/dns-query', 'tls://dns.example.org'])
def test_nameserver_unsupported_url_scheme(nameserver):
    integration = DNSCheck('dns_check', {}, [{'hostname': 'www.example.org', 'nameserver': nameserver}])
    with pytest.raises(ConfigurationError, match='nameserver'):
        integration.load_configuration_models()


def test_nameserver_hostname_resolution():
    integration = DNSCheck('dns_check', {}, [{'hostname': 'www.example.org', 'nameserver': 'ns', 'timeout': 5}])

    def _resolve(qname, rdtype, **kwargs):
        if rdtype == 'A':
            return _mock_answer('ns.corp.example.', ['192.0.2.1', '192.0.2.1', '192.0.2.2'])
        return _mock_answer('ns.corp.example.', ['2001:db8::1', '2001:db8::2'])

    with mock.patch.object(Resolver, 'resolve', side_effect=_resolve) as resolve:
        resolver = integration._get_resolver()

    # Deduplicated, IPv4 before IPv6, and capped at MAX_NAMESERVER_ADDRESSES (3).
    assert resolver.nameservers == ['192.0.2.1', '192.0.2.2', '2001:db8::1']
    assert resolve.call_count == 2
    first_call, second_call = resolve.call_args_list
    assert first_call.args == ('ns', 'A')
    assert first_call.kwargs['search'] is True
    assert 0 < first_call.kwargs['lifetime'] <= 5.0
    # Second query reuses the expanded qname from the first answer and caps its budget.
    assert second_call.args == ('ns.corp.example.', 'AAAA')
    assert second_call.kwargs['search'] is True
    assert 0 < second_call.kwargs['lifetime'] <= 2.5
    assert 0 < resolver.lifetime <= 5.0


@pytest.mark.parametrize(
    'a_result, aaaa_result, expected, expected_calls',
    [
        pytest.param(
            _mock_answer('ns.example.org.', ['192.0.2.1', '192.0.2.2', '192.0.2.3', '192.0.2.4']),
            None,
            ['192.0.2.1', '192.0.2.2', '192.0.2.3'],
            1,
            id='a fills cap and skips aaaa',
        ),
        pytest.param(
            _mock_answer('ns.example.org.', ['192.0.2.1']),
            Timeout(),
            ['192.0.2.1'],
            2,
            id='a succeeds and aaaa times out',
        ),
        pytest.param(
            NoAnswer(),
            _mock_answer('ns.example.org.', ['2001:db8::1']),
            ['2001:db8::1'],
            2,
            id='ipv6-only nameserver',
        ),
    ],
)
def test_nameserver_hostname_fallback_branches(a_result, aaaa_result, expected, expected_calls):
    integration = DNSCheck('dns_check', {}, [{'hostname': 'www.example.org', 'nameserver': 'ns', 'timeout': 5}])

    def _resolve(qname, rdtype, **kwargs):
        result = a_result if rdtype == 'A' else aaaa_result
        if isinstance(result, Exception):
            raise result
        return result

    with mock.patch.object(Resolver, 'resolve', side_effect=_resolve) as resolve:
        resolver = integration._get_resolver()

    assert resolver.nameservers == expected
    assert resolve.call_count == expected_calls


@mock.patch('datadog_checks.dns_check.dns_check.get_precise_time', side_effect=MockTime.time)
@mock.patch.object(Resolver, 'query', side_effect=success_query_mock)
def test_success_nameserver_hostname(mocked_query, mocked_time, aggregator):
    instance = {'name': 'ns_hostname', 'hostname': 'www.example.org', 'nameserver': 'ns.example.org'}
    integration = DNSCheck('dns_check', {}, [instance])

    def _resolve(qname, rdtype, **kwargs):
        if rdtype == 'A':
            return _mock_answer('ns.example.org.', ['192.0.2.1'])
        return _mock_answer('ns.example.org.', [])

    with mock.patch.object(Resolver, 'resolve', side_effect=_resolve):
        integration.check(instance)

    tags = ['instance:ns_hostname', 'resolved_hostname:www.example.org', 'nameserver:ns.example.org', 'record_type:A']
    aggregator.assert_service_check(DNSCheck.SERVICE_CHECK_NAME, status=DNSCheck.OK, tags=tags, count=1)
    aggregator.assert_metric('dns.response_time', tags=tags, count=1, value=1)
    aggregator.assert_metric('dns.can_connect', tags=tags, count=1, value=1)
    aggregator.assert_metric('dns.cant_connect', tags=tags, count=1, value=0)
    aggregator.assert_all_metrics_covered()


@pytest.mark.parametrize(
    'nameserver, side_effect, expected_prefix',
    [
        pytest.param(
            'ns.example.invalid', NXDOMAIN(), 'Unable to resolve nameserver ns.example.invalid: ', id='unknown'
        ),
        pytest.param(
            'empty.example.org',
            lambda qname, rdtype, **kw: _mock_answer('empty.example.org.', []),
            'Unable to resolve nameserver empty.example.org: ',
            id='no records',
        ),
        pytest.param('bad..host', None, 'Unable to resolve nameserver bad..host: ', id='malformed'),
        pytest.param(
            'slow.example.org', Timeout(), 'DNS resolution of nameserver slow.example.org timed out', id='timeout'
        ),
    ],
)
@mock.patch.object(Resolver, 'query')
def test_unresolvable_nameserver(mocked_query, aggregator, nameserver, side_effect, expected_prefix):
    instance = {'name': 'bad_ns', 'hostname': 'www.example.org', 'nameserver': nameserver, 'timeout': 2}
    integration = DNSCheck('dns_check', {}, [instance])

    if side_effect is None:
        # The malformed name fails parsing in dnspython before any network lookup is attempted.
        integration.check(instance)
    else:
        with mock.patch.object(Resolver, 'resolve', side_effect=side_effect):
            integration.check(instance)

    tags = ['instance:bad_ns', 'resolved_hostname:www.example.org', 'nameserver:{}'.format(nameserver), 'record_type:A']
    aggregator.assert_service_check(DNSCheck.SERVICE_CHECK_NAME, status=DNSCheck.CRITICAL, tags=tags, count=1)
    service_check = aggregator.service_checks(DNSCheck.SERVICE_CHECK_NAME)[0]
    assert service_check.message.startswith(expected_prefix)
    aggregator.assert_metric('dns.can_connect', tags=tags, count=1, value=0)
    aggregator.assert_metric('dns.cant_connect', tags=tags, count=1, value=1)
    aggregator.assert_all_metrics_covered()
    mocked_query.assert_not_called()
