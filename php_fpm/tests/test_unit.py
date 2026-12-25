# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
import pytest

from datadog_checks.base.utils.http_exceptions import HTTPClientStatusError
from datadog_checks.php_fpm.php_fpm import BadConfigError, PHPFPMCheck


class FooException(Exception):
    pass


@pytest.fixture
def ignore_untrusted_file_params(datadog_agent, monkeypatch):
    monkeypatch.setitem(datadog_agent._config, 'integration_ignore_untrusted_file_params', True)
    monkeypatch.setitem(datadog_agent._config, 'integration_trusted_providers', ['file'])
    return lambda allowlist: monkeypatch.setitem(datadog_agent._config, 'integration_file_paths_allowlist', allowlist)


def run_from_provider(instance, provider='kubernetes'):
    check = PHPFPMCheck('php_fpm', {}, [instance])
    # The Agent sets the provider after construction, so validation must not run in __init__.
    check.provider = provider
    check.check(instance)


@pytest.mark.parametrize(
    'status_url, use_fastcgi',
    [
        pytest.param('unix:///secret/php-fpm.sock/status', False, id='http path form'),
        pytest.param('unix:///secret/php-fpm.sock/status', True, id='fastcgi'),
        # The route sits under an allowlisted directory, but the client connects to the socket in the authority.
        pytest.param('unix://%2Fsecret%2Fphp-fpm.sock/var/run/status', False, id='http authority form'),
    ],
)
def test_unix_socket_url_blocked_from_untrusted_provider(ignore_untrusted_file_params, status_url, use_fastcgi):
    ignore_untrusted_file_params(['/var/run'])
    with pytest.raises(BadConfigError, match="status_url.*not allowed from untrusted provider"):
        run_from_provider({'status_url': status_url, 'use_fastcgi': use_fastcgi})


@pytest.mark.parametrize(
    'status_url, use_fastcgi',
    [
        pytest.param('unix:///var/run/php-fpm.sock/status', False, id='http path form'),
        pytest.param('unix:///var/run/php-fpm.sock/status', True, id='fastcgi'),
        pytest.param('unix://%2Fvar%2Frun%2Fphp-fpm.sock/status', False, id='http authority form'),
    ],
)
def test_unix_socket_url_allowed_via_allowlist(ignore_untrusted_file_params, status_url, use_fastcgi):
    ignore_untrusted_file_params(['/var/run'])
    # The socket path is allowlisted, so validation passes; the connection failure is swallowed.
    run_from_provider({'status_url': status_url, 'use_fastcgi': use_fastcgi})


def test_unix_socket_url_allowed_from_trusted_provider(ignore_untrusted_file_params):
    ignore_untrusted_file_params([])
    run_from_provider({'status_url': 'unix:///var/run/php-fpm.sock/status'}, provider='file')


def test_http_url_not_gated(ignore_untrusted_file_params):
    ignore_untrusted_file_params([])
    # http(s) URLs are network endpoints, not file paths, so they are never validated.
    run_from_provider({'status_url': 'http://foo:9001/status'})


def test_malformed_status_url_does_not_skip_ping(aggregator, dd_run_check):
    # urlparse raises on an unterminated IPv6 host; the ping must still run and report.
    instance = {'status_url': 'http://[::1/status', 'ping_url': 'http://foo:9001/ping'}
    dd_run_check(PHPFPMCheck('php_fpm', {}, [instance]))
    aggregator.assert_service_check('php_fpm.can_ping', status=PHPFPMCheck.CRITICAL)


def test_bad_config(check):
    with pytest.raises(BadConfigError):
        check.check({})


def test_bad_status(aggregator, dd_run_check):
    instance = {'status_url': 'http://foo:9001/status', 'tags': ['expectedbroken']}
    check = PHPFPMCheck('php_fpm', {}, [instance])
    dd_run_check(check)
    assert len(aggregator.metric_names) == 0


def test_bad_ping(aggregator, dd_run_check):
    instance = {'ping_url': 'http://foo:9001/ping', 'tags': ['some_tag']}
    check = PHPFPMCheck('php_fpm', {}, [instance])
    dd_run_check(check)
    aggregator.assert_service_check(
        'php_fpm.can_ping', status=check.CRITICAL, tags=['ping_url:http://foo:9001/ping', 'some_tag']
    )
    aggregator.all_metrics_asserted()


def test_should_not_retry(check, instance, fake_http):
    """
    backoff only works when response code is 503, otherwise the error
    should bubble up
    """
    fake_http.register_response('GET', instance['status_url'], FooException("Generic http error here"))
    with pytest.raises(FooException):
        check._process_status(instance['status_url'], [], None, False)
    assert len(fake_http.requests) == 1


def test_should_bail_out(check, instance, fake_http, fake_http_response):
    """
    backoff should give up after 3 attempts
    """
    for _ in range(3):
        fake_http_response(instance['status_url'], status_code=503, once=True)
    fake_http_response(instance['status_url'], status_code=200, once=True)

    with pytest.raises(HTTPClientStatusError):
        check._process_status(instance['status_url'], [], None, False)
    assert len(fake_http.requests) == 3


def test_backoff_success(check, instance, aggregator, payload, fake_http_response):
    """
    Success after 2 failed attempts
    """
    instance['ping_url'] = None
    fake_http_response(instance['status_url'], status_code=503, once=True)
    fake_http_response(instance['status_url'], status_code=503, once=True)
    fake_http_response(instance['status_url'], json_data=payload, once=True)

    pool_name = check._process_status(instance['status_url'], [], None, False)
    assert pool_name == 'www'


@pytest.mark.parametrize(
    'test_case, extra_config, expected_options',
    [
        ("old auth config", {'user': 'old_foo', 'password': 'new_bar'}, {'auth': ('old_foo', 'new_bar')}),
        ("new auth config", {'username': 'new_foo', 'password': 'new_bar'}, {'auth': ('new_foo', 'new_bar')}),
        ("legacy ssl config True", {'disable_ssl_validation': False}, {'verify': True}),
        ("legacy ssl config False", {'disable_ssl_validation': True}, {'verify': False}),
        ("legacy ssl config unset", {}, {'verify': True}),
    ],
)
def test_config(test_case, extra_config, expected_options):
    # Configuration resolves when the client is created, so the check is built without fake_http and never run.
    instance = {'ping_url': 'http://foo:9001/ping'}
    instance.update(extra_config)
    check = PHPFPMCheck('php_fpm', {}, instances=[instance])

    for option, value in expected_options.items():
        assert check.http.options[option] == value


@pytest.mark.parametrize('headers', [{}, {'host': 'bar'}], ids=['no user header', 'user host header'])
def test_http_host_sets_host_header(headers):
    instance = {'ping_url': 'http://foo:9001/ping', 'http_host': 'foo', 'headers': headers}
    check = PHPFPMCheck('php_fpm', {}, instances=[instance])

    assert check.http.get_header('Host') == 'foo'
