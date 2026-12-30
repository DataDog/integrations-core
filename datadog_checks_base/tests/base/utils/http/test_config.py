# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import logging
import ssl

import mock
import pytest

from datadog_checks.base.utils.http import STANDARD_FIELDS, RequestsWrapper


class TestTimeout:
    def test_config_default(self):
        instance = {}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        # Assert the timeout is slightly larger than a multiple of 3,
        # which is the default TCP packet retransmission window. See:
        # https://tools.ietf.org/html/rfc2988
        assert 0 < http.options['timeout'][0] % 3 <= 1

    def test_config_timeout(self):
        instance = {'timeout': 24.5}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.options['timeout'] == (24.5, 24.5)

    def test_config_multiple_timeouts(self):
        instance = {'read_timeout': 4, 'connect_timeout': 10}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.options['timeout'] == (10, 4)

    def test_config_init_config_override(self):
        instance = {}
        init_config = {'timeout': 16}
        http = RequestsWrapper(instance, init_config)

        assert http.options['timeout'] == (16, 16)


class TestRequestSize:
    def test_config_default(self):
        instance = {}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.request_size == 16384

    def test_config_correct(self):
        instance = {'request_size': 0.5}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert isinstance(http.request_size, int)
        assert http.request_size == 512


class TestVerify:
    def test_config_default(self):
        instance = {}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.options['verify'] is True

    def test_config_verify(self):
        instance = {'tls_verify': False}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.options['verify'] is False

    def test_config_ca_cert(self):
        instance = {'tls_ca_cert': 'ca_cert'}
        init_config = {}

        with mock.patch.object(ssl.SSLContext, 'load_verify_locations') as mock_load_verify_locations:
            http = RequestsWrapper(instance, init_config)

            assert http.session.verify == 'ca_cert'  # The session attribute instantiates the SSLContext
            assert mock_load_verify_locations.call_count == 1
            assert mock_load_verify_locations.call_args[1]['cafile'] == 'ca_cert'

    def test_config_verify_and_ca_cert(self):
        instance = {'tls_verify': True, 'tls_ca_cert': 'ca_cert'}
        init_config = {}

        with mock.patch.object(ssl.SSLContext, 'load_verify_locations') as mock_load_verify_locations:
            http = RequestsWrapper(instance, init_config)

            assert http.session.verify == 'ca_cert'  # The session attribute instantiates the SSLContext
            assert http.options['verify'] == 'ca_cert'
            assert mock_load_verify_locations.call_count == 1
            assert mock_load_verify_locations.call_args[1]['cafile'] == 'ca_cert'


class TestRemapper:
    def test_legacy_no_proxy(self):
        instance = {'no_proxy': True}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.options['proxies'] == {'http': '', 'https': ''}
        assert http.no_proxy_uris is None

    def test_no_default(self):
        instance = {}
        init_config = {}
        remapper = {'prometheus_timeout': {'name': 'timeout'}}
        http = RequestsWrapper(instance, init_config, remapper)

        assert http.options['timeout'] == (STANDARD_FIELDS['timeout'], STANDARD_FIELDS['timeout'])

    def test_invert(self):
        instance = {'disable_ssl_validation': False}
        init_config = {}
        remapper = {'disable_ssl_validation': {'name': 'tls_verify', 'default': False, 'invert': True}}
        http = RequestsWrapper(instance, init_config, remapper)

        assert http.options['verify'] is True

    def test_invert_without_explicit_default(self):
        instance = {}
        init_config = {}
        remapper = {'disable_ssl_validation': {'name': 'tls_verify', 'invert': True}}
        http = RequestsWrapper(instance, init_config, remapper)

        assert http.options['verify'] is True

    @pytest.mark.parametrize('alias_is_set', [True, False], ids=['explicit-alias', 'absent-alias'])
    def test_standard_override(self, caplog: pytest.LogCaptureFixture, alias_is_set: bool):
        instance = {'tls_verify': True}
        if alias_is_set:
            instance['disable_ssl_validation'] = True
        remapper = {'disable_ssl_validation': {'name': 'tls_verify', 'default': False, 'invert': True}}
        with caplog.at_level(logging.DEBUG):
            http = RequestsWrapper(instance, {}, remapper)

        assert http.options['verify'] is True
        message = "Using HTTP option 'tls_verify' in preference to legacy alias 'disable_ssl_validation'."
        assert (message in caplog.messages) == alias_is_set

    def test_remapping_option_to_itself_does_not_log_alias_precedence(self, caplog: pytest.LogCaptureFixture):
        remapper = {'timeout': {'name': 'timeout', 'default': 5}}
        with caplog.at_level(logging.DEBUG):
            http = RequestsWrapper({'timeout': 7}, {}, remapper)

        assert http.options['timeout'] == (7, 7)
        assert not any('in preference to legacy alias' in message for message in caplog.messages)

    def test_unknown_name_default(self, caplog: pytest.LogCaptureFixture):
        remapper = {'verify_tls': {'name': 'verify', 'default': False}}
        with caplog.at_level(logging.DEBUG):
            http = RequestsWrapper({}, {}, remapper)

        assert http.options['verify'] is True
        assert (
            "Ignoring HTTP option remap from 'verify_tls' to 'verify': 'verify' is not a standard HTTP option."
            in caplog.messages
        )


class TestAllowRedirect:
    def test_allow_redirect_default(self):
        instance = {}
        init_config = {}
        http = RequestsWrapper(instance, init_config)
        assert http.options['allow_redirects'] is True

    def test_allow_redirect_override_default(self):
        instance = {'allow_redirects': False}
        init_config = {}
        http = RequestsWrapper(instance, init_config)
        assert http.options['allow_redirects'] is False

    def test_per_request_override_reaches_the_request(self):
        # requests HEAD defaults to False; cAdvisor requires the explicit per-request value.
        http = RequestsWrapper({}, {})
        assert http.options['allow_redirects'] is True

        with mock.patch('requests.Session.head') as head:
            http.head('https://www.example.com', allow_redirects=False)

        assert head.call_args.kwargs['allow_redirects'] is False
