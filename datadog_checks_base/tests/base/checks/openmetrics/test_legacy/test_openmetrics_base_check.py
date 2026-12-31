import os

import pytest
from mock import patch

from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.checks.openmetrics import OpenMetricsBaseCheck

FIXTURE_PATH = os.path.join(
    os.path.dirname(os.path.realpath(__file__)), '..', '..', '..', '..', 'fixtures', 'bearer_tokens'
)


class TestSignature:
    INIT_CONFIG = {'my_init_config': 'foo bar init config'}
    AGENT_CONFIG = {'my_agent_config': 'foo bar agent config'}

    def test_default_legacy_basic(self):
        check = OpenMetricsBaseCheck('openmetrics_check', self.INIT_CONFIG, self.AGENT_CONFIG)

        assert check.default_instances == {}
        assert check.default_namespace is None
        assert check.agentConfig == {'my_agent_config': 'foo bar agent config'}
        assert check.name == 'openmetrics_check'
        assert check.init_config == {'my_init_config': 'foo bar init config'}

    def test_default_instances_with_list_instances(self):
        instance = {'prometheus_url': 'endpoint'}
        check = OpenMetricsBaseCheck('openmetrics_check', self.INIT_CONFIG, [instance], default_namespace='openmetrics')

        assert check.default_instances == {}
        assert check.default_namespace == 'openmetrics'
        assert 'endpoint' in check.config_map
        assert check.instance == instance
        assert check.agentConfig == {}
        assert check.name == 'openmetrics_check'
        assert check.init_config == {'my_init_config': 'foo bar init config'}

    def test_default_instances_with_tuple_instances(self):
        instance = {'prometheus_url': 'endpoint'}
        check = OpenMetricsBaseCheck(
            'openmetrics_check', self.INIT_CONFIG, (instance,), default_namespace='openmetrics'
        )

        assert check.default_instances == {}
        assert check.default_namespace == 'openmetrics'
        assert 'endpoint' in check.config_map
        assert check.instance == instance
        assert check.agentConfig == {}
        assert check.name == 'openmetrics_check'
        assert check.init_config == {'my_init_config': 'foo bar init config'}

    def test_default_instances_legacy(self):
        instance = {'prometheus_url': 'endpoint'}
        check = OpenMetricsBaseCheck(
            'openmetrics_check', self.INIT_CONFIG, self.AGENT_CONFIG, [instance], default_namespace='openmetrics'
        )

        assert check.default_instances == {}
        assert check.default_namespace == 'openmetrics'
        assert 'endpoint' in check.config_map
        assert check.instance == instance
        assert check.agentConfig == {'my_agent_config': 'foo bar agent config'}
        assert check.name == 'openmetrics_check'
        assert check.init_config == {'my_init_config': 'foo bar init config'}

    def test_default_instances_legacy_kwarg(self):
        instance1 = {'prometheus_url': 'endpoint1'}
        instance2 = {'prometheus_url': 'endpoint2'}
        check = OpenMetricsBaseCheck(
            'openmetrics_check',
            self.INIT_CONFIG,
            self.AGENT_CONFIG,
            instances=[instance1, instance2],
            default_instances={'my_inst': {'foo': 'bar'}},
            default_namespace='openmetrics',
        )

        assert check.default_instances == {'my_inst': {'foo': 'bar'}}
        assert check.default_namespace == 'openmetrics'
        assert 'endpoint1' in check.config_map
        assert 'endpoint2' in check.config_map
        assert check.instance == instance1
        assert check.agentConfig == {'my_agent_config': 'foo bar agent config'}
        assert check.name == 'openmetrics_check'
        assert check.init_config == {'my_init_config': 'foo bar init config'}

    def test_args_legacy(self):
        instance = {'prometheus_url': 'endpoint'}
        check = OpenMetricsBaseCheck(
            'openmetrics_check',
            self.INIT_CONFIG,
            self.AGENT_CONFIG,
            [instance],
            {'my_inst': {'foo': 'bar'}},
            'openmetrics',
        )

        assert check.default_instances == {'my_inst': {'foo': 'bar'}}
        assert check.default_namespace == 'openmetrics'
        assert 'endpoint' in check.config_map
        assert check.instance == instance
        assert check.agentConfig == {'my_agent_config': 'foo bar agent config'}
        assert check.name == 'openmetrics_check'
        assert check.init_config == {'my_init_config': 'foo bar init config'}


def test_rate_override():
    endpoint = "none"
    instance = {
        'prometheus_url': endpoint,
        'metrics': [{"test_rate": "test.rate"}],
        'type_overrides': {"test_rate": "rate"},
    }
    expected_type_overrides = {"test_rate": "rate"}

    check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance], default_namespace="foo")

    processed_type_overrides = check.config_map[endpoint]['type_overrides']
    assert expected_type_overrides == processed_type_overrides


def test_timeout_override():
    endpoint = "none"
    default_instance = {
        'default_namespace': {
            'prometheus_url': endpoint,
            'metrics': [{"test_rate": "test.rate"}],
            'prometheus_timeout': 30,
        }
    }

    instance = {'prometheus_url': endpoint, 'namespace': 'default_namespace'}
    check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance], default_instance, default_namespace="foo")
    assert check.get_scraper_config(instance)['prometheus_timeout'] == 30

    instance = {'prometheus_url': endpoint, 'namespace': 'default_namespace', 'prometheus_timeout': 5}
    check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance], default_instance, default_namespace="foo")
    assert check.get_scraper_config(instance)['prometheus_timeout'] == 5


def test_label_to_hostname_override():
    endpoint = "none"
    default_instance = {
        'default_namespace': {
            'prometheus_url': endpoint,
            'metrics': [{"test_rate": "test.rate"}],
            'label_to_hostname': 'node',
        }
    }

    instance = {'prometheus_url': endpoint, 'namespace': 'default_namespace'}
    check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance], default_instance, default_namespace="foo")
    assert check.get_scraper_config(instance)['label_to_hostname'] == 'node'


def test_get_default_kubernetes_bearer_token():
    endpoint = "none"
    instance = {'prometheus_url': endpoint, 'namespace': 'default_namespace', 'bearer_token_auth': True}
    with patch.object(OpenMetricsBaseCheck, 'KUBERNETES_TOKEN_PATH', os.path.join(FIXTURE_PATH, 'default_token')):
        check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance])
        assert check.get_scraper_config(instance)['_bearer_token'] == 'my default token'


def test_get_custom_bearer_token():
    endpoint = "none"
    custom_path = os.path.join(FIXTURE_PATH, 'custom_token')
    instance = {
        'prometheus_url': endpoint,
        'namespace': 'default_namespace',
        'bearer_token_auth': True,
        'bearer_token_path': custom_path,
    }
    with patch.object(OpenMetricsBaseCheck, 'KUBERNETES_TOKEN_PATH', os.path.join(FIXTURE_PATH, 'default_token')):
        check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance])
        assert check.get_scraper_config(instance)['_bearer_token'] == 'my custom token'


def test_bearer_token_disabled():
    endpoint = "none"
    custom_path = os.path.join(FIXTURE_PATH, 'custom_token')
    instance = {
        'prometheus_url': endpoint,
        'namespace': 'default_namespace',
        'bearer_token_auth': False,
        'bearer_token_path': custom_path,
    }
    with patch.object(OpenMetricsBaseCheck, 'KUBERNETES_TOKEN_PATH', os.path.join(FIXTURE_PATH, 'default_token')):
        check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance])
        assert check.get_scraper_config(instance)['_bearer_token'] is None


def test_bearer_token_not_found():
    endpoint = "none"
    inexistent_file = os.path.join(FIXTURE_PATH, 'inexistent_file')
    instance = {
        'prometheus_url': endpoint,
        'namespace': 'default_namespace',
        'bearer_token_auth': True,
        'bearer_token_path': inexistent_file,
    }
    with pytest.raises(IOError):
        OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance])


def test_bearer_token_auto_http():
    endpoint = "http://localhost:12345/metrics"
    instance = {'prometheus_url': endpoint, 'namespace': 'default_namespace', 'bearer_token_auth': 'tls_only'}
    with patch.object(OpenMetricsBaseCheck, 'KUBERNETES_TOKEN_PATH', os.path.join(FIXTURE_PATH, 'default_token')):
        check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance])
        assert check.get_scraper_config(instance)['_bearer_token'] is None


def test_bearer_token_auto_https():
    endpoint = "https://localhost:12345/metrics"
    instance = {'prometheus_url': endpoint, 'namespace': 'default_namespace', 'bearer_token_auth': 'tls_only'}
    with patch.object(OpenMetricsBaseCheck, 'KUBERNETES_TOKEN_PATH', os.path.join(FIXTURE_PATH, 'default_token')):
        check = OpenMetricsBaseCheck('prometheus_check', {}, {}, [instance])
        assert check.get_scraper_config(instance)['_bearer_token'] == 'my default token'


@pytest.fixture
def ignore_untrusted_file_params(datadog_agent, monkeypatch):
    monkeypatch.setitem(datadog_agent._config, 'integration_ignore_untrusted_file_params', True)
    monkeypatch.setitem(datadog_agent._config, 'integration_trusted_providers', ['file'])
    return lambda allowlist: monkeypatch.setitem(datadog_agent._config, 'integration_file_paths_allowlist', allowlist)


class AgnosticOpenMetricsCheck(OpenMetricsBaseCheck):
    AGNOSTIC_HTTP_CLIENT = True


@pytest.fixture
def default_token_path():
    with patch.object(OpenMetricsBaseCheck, 'KUBERNETES_TOKEN_PATH', os.path.join(FIXTURE_PATH, 'default_token')):
        yield


def build_check(instance: dict, provider: str) -> OpenMetricsBaseCheck:
    check = AgnosticOpenMetricsCheck('prometheus_check', {}, {}, [instance])
    check.provider = provider
    return check


def process_with_default_token(prometheus_url: str, bearer_token_auth: bool | str, provider: str) -> None:
    instance = {'prometheus_url': prometheus_url, 'namespace': 'test', 'bearer_token_auth': bearer_token_auth}
    check = build_check(instance, provider)
    check.process(check.get_scraper_config(instance))


@pytest.mark.parametrize('bearer_token_auth', [True, 'tls_only'])
def test_default_bearer_token_blocked_for_untrusted_provider(
    ignore_untrusted_file_params, default_token_path, fake_http, bearer_token_auth
):
    """Without `bearer_token_path`, the default token file is read, so it must pass the trusted-provider validation."""
    ignore_untrusted_file_params([])

    with pytest.raises(ConfigurationError, match="bearer_token_path.*not allowed from untrusted provider"):
        process_with_default_token('https://localhost:12345/metrics', bearer_token_auth, 'kubernetes')

    assert fake_http.requests == []


@pytest.mark.parametrize(
    'prometheus_url, bearer_token_auth, provider, allowlist',
    [
        pytest.param('http://localhost:12345/metrics', 'tls_only', 'kubernetes', [], id='tls_only over http'),
        pytest.param('https://localhost:12345/metrics', True, 'file', [], id='trusted provider'),
        pytest.param('https://localhost:12345/metrics', True, 'kubernetes', [FIXTURE_PATH], id='allowlisted'),
    ],
)
def test_default_bearer_token_allowed(
    ignore_untrusted_file_params, default_token_path, fake_http, prometheus_url, bearer_token_auth, provider, allowlist
):
    ignore_untrusted_file_params(allowlist)
    fake_http.register_response('GET', prometheus_url, FakeHTTPResponse(content=b''))

    process_with_default_token(prometheus_url, bearer_token_auth, provider)

    assert [request.url for request in fake_http.requests] == [prometheus_url]


@pytest.mark.parametrize('bearer_token_auth', [True, 'tls_only'])
def test_explicit_bearer_token_path_blocked_for_untrusted_provider(
    ignore_untrusted_file_params, fake_http, bearer_token_auth
):
    """An explicit `bearer_token_path` from an untrusted provider reads an attacker-chosen file."""
    ignore_untrusted_file_params([])
    instance = {
        'prometheus_url': 'https://localhost:12345/metrics',
        'namespace': 'test',
        'bearer_token_auth': bearer_token_auth,
        'bearer_token_path': os.path.join(FIXTURE_PATH, 'default_token'),
    }
    check = build_check(instance, 'kubernetes')

    with pytest.raises(ConfigurationError, match="bearer_token_path.*not allowed from untrusted provider"):
        check.process(check.get_scraper_config(instance))

    assert fake_http.requests == []


def test_explicit_bearer_token_path_allowed_via_allowlist(ignore_untrusted_file_params, fake_http):
    ignore_untrusted_file_params([FIXTURE_PATH])
    url = 'https://localhost:12345/metrics'
    instance = {
        'prometheus_url': url,
        'namespace': 'test',
        'bearer_token_auth': True,
        'bearer_token_path': os.path.join(FIXTURE_PATH, 'default_token'),
    }
    fake_http.register_response('GET', url, FakeHTTPResponse(content=b''))
    check = build_check(instance, 'kubernetes')

    check.process(check.get_scraper_config(instance))

    assert [request.url for request in fake_http.requests] == [url]


def test_http_handler_with_bearer_token_blocked_for_untrusted_provider(
    ignore_untrusted_file_params, default_token_path, fake_http
):
    """Subclasses send their own requests through `get_http_handler`, outside `process`."""
    ignore_untrusted_file_params([])
    instance = {'prometheus_url': 'https://localhost:12345/metrics', 'namespace': 'test', 'bearer_token_auth': True}
    check = build_check(instance, 'kubernetes')

    with pytest.raises(ConfigurationError, match="bearer_token_path.*not allowed from untrusted provider"):
        check.get_http_handler(check.get_scraper_config(instance))


POSSIBLE_URLS = ['https://first.example/metrics', 'https://second.example/metrics']


def test_possible_urls_probed_only_after_provider_is_assigned(
    ignore_untrusted_file_params, default_token_path, fake_http
):
    """The probe sends the configured credentials, which can only be validated once the provider is known.

    Under enforcement, a trusted provider must not be rejected for a token path outside the allowlist.
    """
    ignore_untrusted_file_params([])
    instance = {'possible_prometheus_urls': POSSIBLE_URLS, 'namespace': 'test', 'bearer_token_auth': True}
    fake_http.register_response('GET', POSSIBLE_URLS[0], FakeHTTPResponse(status_code=404))
    fake_http.register_response('GET', POSSIBLE_URLS[1], FakeHTTPResponse(content=b''))

    check = AgnosticOpenMetricsCheck('prometheus_check', {}, {}, [instance])
    assert fake_http.requests == []

    check.provider = 'file'
    check.run_check_initializations()

    assert [request.url for request in fake_http.requests] == POSSIBLE_URLS
    assert instance['prometheus_url'] == POSSIBLE_URLS[1]


def test_possible_urls_probe_blocked_for_untrusted_provider(
    ignore_untrusted_file_params, default_token_path, fake_http
):
    ignore_untrusted_file_params([])
    instance = {'possible_prometheus_urls': POSSIBLE_URLS, 'namespace': 'test', 'bearer_token_auth': True}
    check = AgnosticOpenMetricsCheck('prometheus_check', {}, {}, [instance])
    check.provider = 'kubernetes'

    with pytest.raises(ConfigurationError, match="bearer_token_path.*not allowed from untrusted provider"):
        check.run_check_initializations()

    assert fake_http.requests == []
