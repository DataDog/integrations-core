# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import re
from typing import Any

# RFC 6265 uses an HTTP token for the name and allows paired quotes around the value.
COOKIE_NAME_PATTERN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
COOKIE_VALUE_PATTERN = re.compile(r'("?)[\x21\x23-\x2B\x2D-\x3A\x3C-\x5B\x5D-\x7E]*\1')
COOKIE_DOMAIN_LABEL_PATTERN = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.ASCII | re.IGNORECASE)
IPV4_COMPONENT_PATTERN = re.compile(r'[0-9]+|0x[0-9a-f]+', re.ASCII | re.IGNORECASE)


def cookie_scope_domain(domain: str) -> str:
    return domain.lower().removeprefix('.')


def validate_cookie(name: str, value: str, domain: str) -> None:
    if COOKIE_NAME_PATTERN.fullmatch(name) is None:
        raise ValueError('Invalid cookie name')
    if COOKIE_VALUE_PATTERN.fullmatch(value) is None:
        raise ValueError('Invalid cookie value')

    if not domain:
        raise ValueError('Cookie domain must be non-empty')

    labels = domain.removeprefix('.').removesuffix('.').split('.')
    if any(COOKIE_DOMAIN_LABEL_PATTERN.fullmatch(label) is None for label in labels):
        raise ValueError('Cookie domain must be an ASCII DNS name')

    # CookieJar applies DNS suffix matching to IPv4 domains. Reject numeric
    # IPv4 forms, including abbreviated, zero-padded, and hexadecimal spellings.
    if len(labels) <= 4 and all(IPV4_COMPONENT_PATTERN.fullmatch(label) is not None for label in labels):
        raise ValueError('Cannot set session cookies for IPv4 addresses')
    if len(labels) == 1:
        raise ValueError('Cannot set session cookies for single-label hostnames')

    # CookieJar appends `.local` to single-label request hosts, so a cookie set
    # for `printer.local` would also be sent to `printer`.
    if len(labels) == 2 and labels[-1].lower() == 'local':
        raise ValueError('Cannot set session cookies for two-label .local domains')


def __getattr__(name: str) -> Any:
    # This is used to lazily load imports when the path contains subpackages
    if name == 'HostHeaderSSLAdapter':
        from requests_toolbelt.adapters.host_header_ssl import HostHeaderSSLAdapter

        return HostHeaderSSLAdapter

    if name == 'BotoAWSRequestsAuth':
        from aws_requests_auth.boto_utils import BotoAWSRequestsAuth

        return BotoAWSRequestsAuth

    if name == 'oauth2':
        from oauthlib import oauth2

        return oauth2

    if name == 'cryptography_serialization':
        from cryptography.hazmat.primitives import serialization

        return serialization

    if name == 'cryptography_x509_load_certificate':
        from cryptography.x509 import load_der_x509_certificate

        return load_der_x509_certificate

    if name == 'cryptography_x509_load_pem_certificates':
        from cryptography.x509 import load_pem_x509_certificates

        return load_pem_x509_certificates

    if name == 'cryptography_x509_ExtensionNotFound':
        from cryptography.x509.extensions import ExtensionNotFound

        return ExtensionNotFound

    if name == 'cryptography_x509_AuthorityInformationAccessOID':
        from cryptography.x509.oid import AuthorityInformationAccessOID

        return AuthorityInformationAccessOID

    if name == 'cryptography_x509_ExtensionOID':
        from cryptography.x509.oid import ExtensionOID

        return ExtensionOID

    raise AttributeError(f'`{__name__}` object has no attribute `{name}`')
