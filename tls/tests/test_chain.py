# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import NameOID
from pytest_mock import MockerFixture

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.tls import TLSCheck
from datadog_checks.tls.chain import assess_chain, describe_chain
from datadog_checks.tls.const import SERVICE_CHECK_CHAIN_ALGORITHMS

pytestmark = pytest.mark.unit

PrivateKey = rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey
Credentials = tuple[x509.Certificate, PrivateKey]


@pytest.fixture(scope='session', autouse=True)
def certs() -> None:
    """These tests generate their own certificates and do not need the Docker certificate fixture."""


def make_key(key_type: str) -> PrivateKey:
    if key_type == 'p256':
        return ec.generate_private_key(ec.SECP256R1())
    if key_type == 'p384':
        return ec.generate_private_key(ec.SECP384R1())
    return rsa.generate_private_key(public_exponent=65537, key_size=int(key_type.removeprefix('rsa')))


SHA256_WITH_RSA_OID = bytes.fromhex('06092a864886f70d01010b')
SHA1_WITH_RSA_OID = bytes.fromhex('06092a864886f70d010105')


def resign_with_sha1(cert: x509.Certificate, issuer_key: rsa.RSAPrivateKey) -> x509.Certificate:
    """Re-sign an RSA-signed certificate with SHA-1, which cryptography refuses to do.

    Both OIDs and both signatures have the same length, so they can be replaced in place.
    """
    der = cert.public_bytes(serialization.Encoding.DER).replace(SHA256_WITH_RSA_OID, SHA1_WITH_RSA_OID)
    tbs = x509.load_der_x509_certificate(der).tbs_certificate_bytes
    signature = issuer_key.sign(tbs, padding.PKCS1v15(), hashes.SHA1())
    return x509.load_der_x509_certificate(der[: -len(signature)] + signature)


def make_certificate(
    name: str,
    key_type: str,
    issuer: Credentials | None = None,
    *,
    ca: bool = True,
    sha1: bool = False,
) -> Credentials:
    key = make_key(key_type)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer_name, issuer_key = (issuer[0].subject, issuer[1]) if issuer else (subject, key)
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(issuer_key, hashes.SHA256())
    )
    return (resign_with_sha1(cert, issuer_key) if sha1 else cert), key


def make_chain(
    root_key: str = 'rsa2048',
    intermediate_key: str = 'rsa2048',
    leaf_key: str = 'rsa2048',
    *,
    root_sha1: bool = False,
    intermediate_sha1: bool = False,
) -> list[Credentials]:
    """Return leaf, intermediate, and root credentials, each signed with SHA-256 unless set to SHA-1."""
    root = make_certificate('Test Root', root_key, sha1=root_sha1)
    intermediate = make_certificate('Test Intermediate', intermediate_key, root, sha1=intermediate_sha1)
    leaf = make_certificate('localhost', leaf_key, intermediate, ca=False)
    return [leaf, intermediate, root]


@pytest.mark.parametrize(
    'chain, expected_status, expected_problem',
    [
        pytest.param(make_chain(), TLSCheck.OK, None, id='rsa-2048'),
        pytest.param(make_chain(intermediate_key='p384', root_key='p384'), TLSCheck.OK, None, id='p384-intermediate'),
        pytest.param(make_chain(leaf_key='p256'), TLSCheck.OK, None, id='p256-leaf-is-exempt'),
        pytest.param(
            make_chain(intermediate_key='p256'),
            TLSCheck.WARNING,
            'intermediate CN=Test Intermediate has an ECDSA P-256 key, which browsers may reject after 2027-03-15',
            id='p256-intermediate',
        ),
        pytest.param(
            make_chain(root_key='p256'),
            TLSCheck.WARNING,
            'root CN=Test Root has an ECDSA P-256 key, which browsers may reject after 2027-03-15',
            id='p256-root',
        ),
        pytest.param(
            make_chain(intermediate_sha1=True),
            TLSCheck.CRITICAL,
            'intermediate CN=Test Intermediate is signed with sha1WithRSAEncryption',
            id='sha1-intermediate-signature',
        ),
        pytest.param(make_chain(root_sha1=True), TLSCheck.OK, None, id='root-self-signature-is-not-judged'),
        pytest.param(
            make_chain(intermediate_key='rsa1024'),
            TLSCheck.CRITICAL,
            'intermediate CN=Test Intermediate has a 1024-bit RSA key',
            id='rsa-1024-intermediate',
        ),
        pytest.param(
            make_chain(leaf_key='rsa1024'),
            TLSCheck.CRITICAL,
            'leaf CN=localhost has a 1024-bit RSA key',
            id='rsa-1024-leaf',
        ),
    ],
)
def test_assess_chain(chain: list[Credentials], expected_status: int, expected_problem: str | None):
    assessment = assess_chain(describe_chain([cert for cert, _ in chain]))

    assert assessment.status == expected_status
    assert assessment.problems == ([expected_problem] if expected_problem else [])


def test_assess_chain_reports_the_most_severe_status():
    chain = make_chain(intermediate_key='p256', leaf_key='rsa1024')

    assessment = assess_chain(describe_chain([cert for cert, _ in chain]))

    assert assessment.status == TLSCheck.CRITICAL
    assert len(assessment.problems) == 2


def write_bundle(path: Path, certificates: list[x509.Certificate]) -> str:
    path.write_bytes(b''.join(cert.public_bytes(serialization.Encoding.PEM) for cert in certificates))
    return str(path)


@pytest.mark.parametrize(
    'enabled, expected_count',
    [pytest.param(True, 1, id='enabled'), pytest.param(False, 0, id='disabled')],
)
def test_local_bundle(tmp_path: Path, aggregator: AggregatorStub, enabled: bool, expected_count: int):
    # Every certificate of a local PEM bundle is assessed, not only the leaf the other service checks use.
    leaf, intermediate, _ = make_chain(intermediate_key='p256')
    path = write_bundle(tmp_path / 'bundle.pem', [leaf[0], intermediate[0]])
    check = TLSCheck(
        'tls', {}, [{'local_cert_path': path, 'tls_validate_hostname': False, 'check_chain_algorithms': enabled}]
    )

    check.check(None)

    aggregator.assert_service_check(
        SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.WARNING, tags=check._tags, count=expected_count
    )


def serve_and_check(check: TLSCheck, server_context: ssl.SSLContext, mocker: MockerFixture) -> None:
    """Run a check against a real TLS server."""

    def accept(server_socket: socket.socket) -> None:
        with server_context.wrap_socket(server_socket, server_side=True):
            pass

    client_socket, server_socket = socket.socketpair()
    with client_socket, server_socket, ThreadPoolExecutor(max_workers=1) as executor:
        for sock in (client_socket, server_socket):
            sock.settimeout(5)
        accepted = executor.submit(accept, server_socket)
        mocker.patch.object(check, 'create_connection', return_value=client_socket)
        check.check(None)
        accepted.result(timeout=5)


@pytest.mark.parametrize(
    'tls_verify, expected_status',
    [
        # The P-256 root is only known from the trust store, through the verified chain.
        pytest.param(True, TLSCheck.WARNING, id='verified'),
        # With verification disabled, only the chain the server sent is assessed.
        pytest.param(False, TLSCheck.OK, id='unverified'),
    ],
)
def test_remote_chain(
    tmp_path: Path, mocker: MockerFixture, aggregator: AggregatorStub, tls_verify: bool, expected_status: int
):
    leaf, intermediate, root = make_chain(root_key='p256')
    root_path = write_bundle(tmp_path / 'root.pem', [root[0]])
    chain_path = write_bundle(tmp_path / 'chain.pem', [leaf[0], intermediate[0]])
    key_path = tmp_path / 'leaf.key'
    key_path.write_bytes(
        leaf[1].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(chain_path, str(key_path))
    # A configured CA certificate turns verification on, so only set it when verifying.
    instance = (
        {'server': 'localhost', 'tls_ca_cert': root_path}
        if tls_verify
        else {'server': 'localhost', 'tls_verify': False}
    )
    check = TLSCheck('tls', {}, [instance])

    serve_and_check(check, server_context, mocker)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=expected_status, tags=check._tags, count=1)
