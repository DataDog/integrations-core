# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
import json
import random
import socket
import time
from io import StringIO
from urllib.parse import unquote, urlparse

from datadog_checks.base import AgentCheck, is_affirmative
from datadog_checks.base.utils.models.validation.security import check_field_trusted_provider
from datadog_checks.base.utils.time import get_precise_time

# Flup package does not exist anymore so what's needed is vendored
# flup.client.fcgi_app.FCGIApp flup-py3 version 1.0.3
from .vendor.fcgi_app import FCGIApp


def get_connection(self):
    if self._connect is not None:
        if isinstance(self._connect, str):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(self._connect)
        elif hasattr(socket, 'create_connection'):
            sock = socket.create_connection(self._connect)
        else:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.connect(self._connect)
        return sock


FCGIApp._getConnection = get_connection
# Relax param filtering
FCGIApp._environPrefixes.extend(('DOCUMENT_', 'SCRIPT_'))
DEFAULT_TIMEOUT = 10


class BadConfigError(Exception):
    pass


class PHPFPMCheck(AgentCheck):
    """
    Tracks basic php-fpm metrics via the status module
    Requires php-fpm pools to have the status option.
    See http://www.php.net/manual/de/install.fpm.configuration.php#pm.status-path for more details
    """

    AGNOSTIC_HTTP_CLIENT = True

    SERVICE_CHECK_NAME = 'php_fpm.can_ping'
    STATUS_DURATION_NAME = 'php_fpm.status.duration'

    GAUGES = {
        'listen queue': 'php_fpm.listen_queue.size',
        'idle processes': 'php_fpm.processes.idle',
        'active processes': 'php_fpm.processes.active',
        'total processes': 'php_fpm.processes.total',
        'max active processes': 'php_fpm.processes.max_active',
    }

    MONOTONIC_COUNTS = {
        'accepted conn': 'php_fpm.requests.accepted',
        'max children reached': 'php_fpm.processes.max_reached',
        'slow requests': 'php_fpm.requests.slow',
    }

    HTTP_CONFIG_REMAPPER = {
        'user': {'name': 'username'},
        'disable_ssl_validation': {'name': 'tls_verify', 'invert': True, 'default': False},
    }

    def __init__(self, name, init_config, instances):
        super(PHPFPMCheck, self).__init__(name, init_config, instances)
        if 'http_host' in self.instance:
            self.http.set_header('Host', self.instance['http_host'])

    def check(self, instance):
        status_url = instance.get('status_url')
        ping_url = instance.get('ping_url')
        use_fastcgi = is_affirmative(instance.get('use_fastcgi', False))
        ping_reply = instance.get('ping_reply')
        sock_timeout = instance.get('timeout', DEFAULT_TIMEOUT)

        tags = instance.get('tags', [])
        http_host = instance.get('http_host')

        if status_url is None and ping_url is None:
            raise BadConfigError("No status_url or ping_url specified for this instance")

        if status_url is not None:
            self._check_trusted_socket_url('status_url', status_url, use_fastcgi)
        if ping_url is not None:
            self._check_trusted_socket_url('ping_url', ping_url, use_fastcgi)

        socket.setdefaulttimeout(sock_timeout)
        pool = None
        if status_url is not None:
            try:
                pool = self._process_status(status_url, tags, http_host, use_fastcgi)
            except Exception as e:
                self.log.error("Error running php_fpm check: %s", e)

        if ping_url is not None:
            self._process_ping(ping_url, ping_reply, tags, pool, http_host, use_fastcgi)

    def _process_status(self, status_url, tags, http_host, use_fastcgi):
        data = {}
        try:
            if use_fastcgi:
                check_start_time = get_precise_time()
                data = json.loads(self.request_fastcgi(status_url, query='json'))
                check_duration = get_precise_time() - check_start_time
            else:
                # TODO: adding the 'full' parameter gets you per-process detailed
                # information, which could be nice to parse and output as metrics
                max_attempts = 3
                for i in range(max_attempts):
                    check_start_time = get_precise_time()
                    resp = self.http.get(status_url, params={'json': True})
                    check_duration = get_precise_time() - check_start_time

                    # Exponential backoff, wait at most (max_attempts - 1) times in case we get a 503.
                    # Delay in seconds is (2^i + random amount of seconds between 0 and 1)
                    # 503s originated here: https://github.com/php/php-src/blob/d84ef96/sapi/fpm/fpm/fpm_status.c#L96
                    if resp.status_code == 503 and i < max_attempts - 1:
                        # retry
                        time.sleep(2**i + random.random())
                        continue

                    resp.raise_for_status()
                    data = resp.json()

                    # successfully got a response, exit the backoff system
                    break
        except Exception as e:
            self.log.error("Failed to get metrics from %s: %s", status_url, e)
            raise

        pool_name = data.get('pool', 'default')
        metric_tags = tags + ["pool:{0}".format(pool_name)]
        if http_host is not None:
            metric_tags += ["http_host:{0}".format(http_host)]

        self.gauge(self.STATUS_DURATION_NAME, check_duration, tags=metric_tags)

        for key, mname in self.GAUGES.items():
            if key not in data:
                self.log.warning("Gauge metric %s is missing from FPM status", key)
                continue
            self.gauge(mname, int(data[key]), tags=metric_tags)

        for key, mname in self.MONOTONIC_COUNTS.items():
            if key not in data:
                self.log.warning("Counter metric %s is missing from FPM status", key)
                continue
            self.monotonic_count(mname, int(data[key]), tags=metric_tags)

        # return pool, to tag the service check with it if we have one
        return pool_name

    def _process_ping(self, ping_url, ping_reply, tags, pool_name, http_host, use_fastcgi):
        if ping_reply is None:
            ping_reply = 'pong'

        sc_tags = ["ping_url:{0}".format(ping_url)] + tags
        if http_host is not None:
            sc_tags += ["http_host:{0}".format(http_host)]

        try:
            # TODO: adding the 'full' parameter gets you per-process detailed
            # information, which could be nice to parse and output as metrics
            if use_fastcgi:
                response = self.request_fastcgi(ping_url).decode('utf-8')
            else:
                resp = self.http.get(ping_url)
                resp.raise_for_status()
                response = resp.text

            if ping_reply not in response:
                raise Exception("Received unexpected reply to ping: {}".format(response))

        except Exception as e:
            self.log.error("Failed to ping FPM pool %s on URL %s: %s", pool_name, ping_url, e)
            self.service_check(self.SERVICE_CHECK_NAME, AgentCheck.CRITICAL, tags=sc_tags, message=str(e))
        else:
            self.service_check(self.SERVICE_CHECK_NAME, AgentCheck.OK, tags=sc_tags)

    def _check_trusted_socket_url(self, field_name, url, use_fastcgi):
        # Only unix:// URLs carry a filesystem socket path; http(s) endpoints are network
        # locations the file-path allowlist does not apply to, so they are left untouched.
        try:
            parsed_url = urlparse(url)
        except ValueError:
            # The request handlers report malformed URLs, so a bad status_url does not stop the ping.
            return
        if parsed_url.scheme != 'unix':
            return
        try:
            check_field_trusted_provider(
                field_name, self._unix_socket_path(parsed_url, use_fastcgi), self.security_config
            )
        except ValueError as e:
            raise BadConfigError(str(e)) from None

    @staticmethod
    def _unix_socket_path(parsed_url, use_fastcgi):
        """Return the socket path the selected transport connects to, so the allowlist judges that file."""
        # The HTTP client also accepts the socket percent-encoded in the authority, e.g. `unix://%2Frun%2Fphp.sock/status`.
        if not use_fastcgi and parsed_url.netloc:
            return unquote(parsed_url.netloc)
        # Same extraction as request_fastcgi and the HTTP client's path form: `unix:///path/to/file.sock/route`.
        sock_file, has_dot_sock, _ = parsed_url.path.partition('.sock')
        if not has_dot_sock and not use_fastcgi:
            return parsed_url.path
        return sock_file + '.sock'

    @classmethod
    def request_fastcgi(cls, url, query=''):
        parsed_url = urlparse(url)

        if parsed_url.scheme == "unix":
            # Example of expected format: unix:///path/to/file.sock/ping
            sock_file, _, route = parsed_url.path.partition('.sock')
            sock_file += '.sock'
            hostname = 'localhost'
            port = '80'
            fcgi = FCGIApp(connect=sock_file)
        else:
            hostname = parsed_url.hostname
            if hostname == 'localhost':
                hostname = '127.0.0.1'
            port = str(parsed_url.port or 9000)
            route = parsed_url.path
            fcgi = FCGIApp(host=hostname, port=port)

        env = {
            'CONTENT_LENGTH': '0',
            'CONTENT_TYPE': '',
            'DOCUMENT_ROOT': '/',
            'GATEWAY_INTERFACE': 'FastCGI/1.1',
            'QUERY_STRING': query,
            'REDIRECT_STATUS': '200',
            'REMOTE_ADDR': '127.0.0.1',
            'REMOTE_PORT': '80',
            'REQUEST_METHOD': 'GET',
            'REQUEST_URI': route,
            'SCRIPT_FILENAME': route,
            'SCRIPT_NAME': route,
            'SERVER_ADDR': hostname,
            'SERVER_NAME': hostname,
            'SERVER_PORT': port,
            'SERVER_PROTOCOL': 'HTTP/1.1',
            'SERVER_SOFTWARE': 'datadog-php-fpm',
            'wsgi.errors': StringIO(),
            'wsgi.input': StringIO(),
        }

        # Return first response
        return fcgi(env, lambda *args, **kwargs: '')[0]
