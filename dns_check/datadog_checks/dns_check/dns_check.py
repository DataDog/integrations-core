# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import unicode_literals

from typing import List, Optional  # noqa: F401
from urllib.parse import urlparse

import dns.exception
import dns.inet
import dns.resolver

from datadog_checks.base import AgentCheck, ConfigurationError
from datadog_checks.base.utils.time import get_precise_time


class DNSCheck(AgentCheck):
    SERVICE_CHECK_NAME = 'dns.can_resolve'
    DEFAULT_TIMEOUT = 5
    MAX_NAMESERVER_ADDRESSES = 3

    def __init__(self, name, init_config, instances):
        inst = instances[0]
        inst.setdefault("name", "dns-check-0")

        super(DNSCheck, self).__init__(name, init_config, instances)
        self.hostname = self.instance.get('hostname')  # type: str
        if not self.hostname:
            raise ConfigurationError('A valid "hostname" must be specified')
        self.nameserver = self.instance.get('nameserver')  # type: Optional[str]
        if self.nameserver and '://' in self.nameserver and urlparse(self.nameserver).scheme != 'https':
            raise ConfigurationError(
                'Unsupported nameserver URL scheme in "{}": only https:// (DNS-over-HTTPS) is supported'.format(
                    self.nameserver
                )
            )
        self.timeout = float(self.instance.get('timeout', init_config.get('default_timeout', self.DEFAULT_TIMEOUT)))  # type: float

        self.record_type = self.instance.get('record_type', 'A')  # type: str
        resolved_as = self.instance.get('resolves_as', '')
        if resolved_as and self.record_type not in ['A', 'CNAME', 'MX']:
            raise ConfigurationError('"resolves_as" can currently only support A, CNAME and MX records')
        self.resolves_as_ips = [x.strip().lower() for x in resolved_as.split(',')] if resolved_as else []  # type: List[str]

        self.base_tags = self.instance.get('tags', []) + [
            'resolved_hostname:{}'.format(self.hostname),
            'instance:{}'.format(self.instance.get('name', self.hostname)),
            'record_type:{}'.format(self.record_type),
        ]
        if resolved_as:
            self.base_tags.append('resolved_as:{}'.format(resolved_as))

    def _get_resolver(self):
        # type: () -> dns.resolver.Resolver
        # Fetches the conf and creates a resolver accordingly
        resolver = dns.resolver.Resolver()  # type: dns.resolver.Resolver
        resolver.lifetime = self.timeout

        # If a specific DNS server was defined use it, else use the system default
        nameserver_port = self.instance.get('nameserver_port')  # type: Optional[int]
        if self.nameserver:
            if dns.inet.is_address(self.nameserver) or urlparse(self.nameserver).scheme == 'https':
                resolver.nameservers = [self.nameserver]
            else:
                deadline = get_precise_time() + self.timeout
                resolver.nameservers = self._get_nameserver_addresses(resolver, self.nameserver, deadline)
                remaining = deadline - get_precise_time()
                if remaining <= 0:
                    raise dns.exception.Timeout()
                resolver.lifetime = remaining
        if nameserver_port is not None:
            resolver.port = nameserver_port

        return resolver

    def _get_nameserver_addresses(self, resolver: dns.resolver.Resolver, nameserver: str, deadline: float) -> list[str]:
        """Return the addresses dnspython should query for the configured `nameserver`.

        IP addresses and `https://` DNS-over-HTTPS URLs are passed through as is. Anything else is
        treated as a hostname and resolved via the host's configured DNS servers on every run
        (bounded by `deadline`, with search domains enabled) so that record changes are picked up.
        Raises `dns.exception.DNSException` when resolution fails or times out.
        """
        if dns.inet.is_address(nameserver) or urlparse(nameserver).scheme == 'https':
            return [nameserver]

        addresses = []
        last_error = None
        qname = nameserver

        for rdtype in ('A', 'AAAA'):
            if len(addresses) >= self.MAX_NAMESERVER_ADDRESSES:
                break
            remaining = deadline - get_precise_time()
            if remaining <= 0:
                if addresses:
                    break
                raise dns.exception.Timeout()
            query_lifetime = min(remaining, self.timeout / 2) if addresses else remaining
            try:
                answer = resolver.resolve(
                    qname,
                    rdtype,
                    lifetime=query_lifetime,
                    search=True,
                )
            except (dns.resolver.NXDOMAIN, dns.exception.SyntaxError):
                raise
            except dns.exception.DNSException as e:
                last_error = e
                continue
            if answer.rrset is not None:
                qname = answer.qname
                for rdata in answer.rrset:
                    address = rdata.to_text()
                    if address not in addresses:
                        addresses.append(address)
                        if len(addresses) >= self.MAX_NAMESERVER_ADDRESSES:
                            break

        if not addresses:
            if last_error is not None:
                raise last_error
            raise dns.resolver.NoAnswer()

        self.log.debug('Resolved nameserver "%s" to %s', nameserver, addresses)
        return addresses

    def check(self, _):
        # Perform the DNS query, and report its duration as a gauge
        try:
            resolver = self._get_resolver()
        except dns.exception.Timeout:
            if self.nameserver:
                self.log.error('DNS resolution of nameserver %s timed out', self.nameserver)
                self.report_as_service_check(
                    AgentCheck.CRITICAL, 'DNS resolution of nameserver {} timed out'.format(self.nameserver)
                )
            else:
                self.log.error('DNS resolution of %s timed out', self.hostname)
                self.report_as_service_check(
                    AgentCheck.CRITICAL, 'DNS resolution of {} timed out'.format(self.hostname)
                )
            return
        except dns.exception.DNSException as e:
            if self.nameserver:
                self.log.error('Unable to resolve nameserver %s: %s', self.nameserver, e)
                self.report_as_service_check(
                    AgentCheck.CRITICAL, 'Unable to resolve nameserver {}: {}'.format(self.nameserver, e)
                )
            else:
                self.log.exception('DNS resolution of %s has failed.', self.hostname)
                self.report_as_service_check(
                    AgentCheck.CRITICAL, 'DNS resolution of {} has failed'.format(self.hostname)
                )
            return

        try:
            self.log.debug('Querying "%s" record for hostname "%s"...', self.record_type, self.hostname)
            if self.record_type == "NXDOMAIN":
                try:
                    t0 = get_precise_time()
                    resolver.query(self.hostname)
                except dns.resolver.NXDOMAIN:
                    # Timing here to get the time it takes for us to get the NXDOMAIN Exception
                    response_time = get_precise_time() - t0
                else:
                    raise AssertionError("Expected an NXDOMAIN, got a result.")
            else:
                t0 = get_precise_time()
                answer = resolver.query(self.hostname, rdtype=self.record_type)  # dns.resolver.Answer
                response_time = get_precise_time() - t0

                assert any(it.to_text() for it in answer.rrset.items)

                if self.resolves_as_ips:
                    self._check_answer(answer)

        except dns.exception.Timeout:
            self.log.error('DNS resolution of %s timed out', self.hostname)
            self.report_as_service_check(AgentCheck.CRITICAL, 'DNS resolution of {} timed out'.format(self.hostname))

        except Exception:
            self.log.exception('DNS resolution of %s has failed.', self.hostname)
            self.report_as_service_check(AgentCheck.CRITICAL, 'DNS resolution of {} has failed'.format(self.hostname))

        else:
            tags = self._get_tags()
            if response_time > 0:
                self.gauge('dns.response_time', response_time, tags=tags)
            self.log.debug('Resolved hostname: %s', self.hostname)
            self.report_as_service_check(AgentCheck.OK)

    def _check_answer(self, answer):
        # type: (dns.resolver.Answer) -> None
        number_of_results = len(answer.rrset.items)

        assert len(self.resolves_as_ips) == number_of_results
        result_ips = []
        for rip in answer.rrset.items:
            result = rip.to_text().lower()
            if result.endswith('.'):
                result = result[:-1]
            result_ips.append(result)

        for ip in self.resolves_as_ips:
            assert ip in result_ips

    def _get_tags(self):
        nameserver = ''
        try:
            nameserver = self.nameserver or dns.resolver.Resolver().nameservers[0]
        except IndexError:
            self.log.error('No DNS server was found on this host.')

        return self.base_tags + ['nameserver:{}'.format(nameserver)]

    def report_as_service_check(self, status, msg=None):
        tags = self._get_tags()
        if status != AgentCheck.OK:
            self.gauge("dns.can_connect", 0, tags=tags)
            self.gauge("dns.cant_connect", 1, tags=tags)
        else:
            self.gauge("dns.can_connect", 1, tags=tags)
            self.gauge("dns.cant_connect", 0, tags=tags)
        self.service_check(self.SERVICE_CHECK_NAME, status, tags=tags, message=msg)
