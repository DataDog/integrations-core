# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID
from pytest_mock import MockerFixture

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.tls import TLSCheck
from datadog_checks.tls.chain import assess_chain, describe_chain, summarize_problems
from datadog_checks.tls.const import SERVICE_CHECK_CHAIN_ALGORITHMS, SERVICE_CHECK_VALIDATION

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


# DER-encoded OIDs of RSA signature algorithms, all the same length.
RSA_SIGNATURE_OIDS = {
    'sha256': bytes.fromhex('06092a864886f70d01010b'),
    'sha1': bytes.fromhex('06092a864886f70d010105'),
    'md5': bytes.fromhex('06092a864886f70d010104'),
    'md4': bytes.fromhex('06092a864886f70d010103'),
    'md2': bytes.fromhex('06092a864886f70d010102'),
}


def relabel_signature(cert: x509.Certificate, algorithm: str) -> x509.Certificate:
    """Relabel an RSA SHA-256 signature as a weak algorithm, which cryptography refuses to sign with.

    The signature bytes stay SHA-256, so it no longer verifies; the assessment only reads the algorithm.
    """
    der = cert.public_bytes(serialization.Encoding.DER)
    return x509.load_der_x509_certificate(der.replace(RSA_SIGNATURE_OIDS['sha256'], RSA_SIGNATURE_OIDS[algorithm]))


def make_certificate(
    name: str,
    key_type: str,
    issuer: Credentials | None = None,
    *,
    ca: bool = True,
    signature: str = 'sha256',
    key_ids: bool = False,
) -> Credentials:
    key = make_key(key_type)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer_name, issuer_key = (issuer[0].subject, issuer[1]) if issuer else (subject, key)
    now = datetime.now(timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
    )
    if key_ids:
        builder = builder.add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        ).add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
    cert = builder.sign(issuer_key, hashes.SHA256())
    return (cert if signature == 'sha256' else relabel_signature(cert, signature)), key


def make_chain(
    root_key: str = 'rsa2048',
    intermediate_key: str = 'rsa2048',
    leaf_key: str = 'rsa2048',
    *,
    root_signature: str = 'sha256',
    intermediate_signature: str = 'sha256',
) -> list[Credentials]:
    """Return leaf, intermediate, and root credentials. Each signature names the algorithm that signed it."""
    root = make_certificate('Test Root', root_key, signature=root_signature)
    intermediate = make_certificate('Test Intermediate', intermediate_key, root, signature=intermediate_signature)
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
            'intermediate CN=Test Intermediate has an ECDSA P-256 key; '
            'browsers reject P-256 CA keys starting 2027-03-15',
            id='p256-intermediate',
        ),
        pytest.param(
            make_chain(root_key='p256'),
            TLSCheck.WARNING,
            'root CN=Test Root has an ECDSA P-256 key; browsers reject P-256 CA keys starting 2027-03-15',
            id='p256-root',
        ),
        pytest.param(
            [make_certificate('Test Root', 'p256')],
            TLSCheck.WARNING,
            'root CN=Test Root has an ECDSA P-256 key; browsers reject P-256 CA keys starting 2027-03-15',
            id='lone-self-signed-p256-root',
        ),
        *[
            pytest.param(
                make_chain(intermediate_signature=algorithm),
                TLSCheck.CRITICAL,
                f'intermediate CN=Test Intermediate is signed with {name}',
                id=f'{algorithm}-intermediate-signature',
            )
            for algorithm, name in [
                ('sha1', 'sha1WithRSAEncryption'),
                ('md5', 'md5WithRSAEncryption'),
                # cryptography has no name for these, so the dotted OID is shown.
                ('md4', '1.2.840.113549.1.1.3'),
                ('md2', '1.2.840.113549.1.1.2'),
            ]
        ],
        pytest.param(make_chain(root_signature='sha1'), TLSCheck.OK, None, id='root-self-signature-is-not-judged'),
        # The first certificate is the one the endpoint presents, so its self-signature is judged.
        pytest.param(
            [make_certificate('localhost', 'rsa2048', ca=False, signature='sha1')],
            TLSCheck.CRITICAL,
            'root CN=localhost is signed with sha1WithRSAEncryption',
            id='served-self-signed-sha1',
        ),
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
    assessment = assess_chain(describe_chain([cert for cert, _ in chain]), public_trust=True, served=True)

    assert assessment.status == expected_status
    assert assessment.problems == ([expected_problem] if expected_problem else [])


def test_lone_self_signed_root_with_unverifiable_signature_is_a_root():
    # cryptography cannot verify MD5 signatures, so the root is recognized by its key identifiers instead.
    root = make_certificate('Test Root', 'rsa2048', signature='md5', key_ids=True)[0]

    assert [cert.position for cert in describe_chain([root])] == ['root']


def test_self_issued_certificate_naming_another_key_is_a_leaf():
    # On a key rollover, a self-issued certificate is signed by the previous key, which the AKI names.
    old_key = make_certificate('localhost', 'rsa2048', key_ids=True)
    rollover = make_certificate('localhost', 'rsa2048', old_key, signature='md5', key_ids=True)[0]

    assert [cert.position for cert in describe_chain([rollover])] == ['leaf']


@pytest.mark.parametrize(
    'key_ids',
    [
        pytest.param(True, id='authority-key-id-names-old-key'),
        # Without key identifiers, the weak signature cannot be checked either way; mid-chain, it is judged.
        pytest.param(False, id='no-key-ids'),
    ],
)
def test_rollover_intermediate_signature_is_judged(key_ids: bool):
    # A rollover certificate shares the CA's name but is signed by the previous CA key, so it is not a
    # root and its signature is assessed.
    old_root = make_certificate('Test Root', 'rsa2048', key_ids=key_ids)
    rollover = make_certificate('Test Root', 'rsa2048', old_root, signature='sha1', key_ids=key_ids)
    leaf = make_certificate('localhost', 'rsa2048', rollover, ca=False)

    assessment = assess_chain(describe_chain([leaf[0], rollover[0], old_root[0]]), public_trust=True, served=True)

    assert assessment.status == TLSCheck.CRITICAL
    assert assessment.problems == ['intermediate CN=Test Root is signed with sha1WithRSAEncryption']


def test_p256_ca_rule_only_applies_to_public_trust():
    # Weak signatures and small RSA keys are flagged in a private PKI too; the browser P-256 rule is not.
    chain = [cert for cert, _ in make_chain(intermediate_key='p256', leaf_key='rsa1024')]

    assessment = assess_chain(describe_chain(chain), public_trust=False, served=True)

    assert assessment.problems == ['leaf CN=localhost has a 1024-bit RSA key']


@pytest.mark.parametrize(
    'count, expected',
    [
        pytest.param(5, 'p0; p1; p2; p3; p4', id='at-limit'),
        pytest.param(7, 'p0; p1; p2; p3; p4; and 2 more', id='over-limit'),
    ],
)
def test_summarize_problems(count: int, expected: str):
    assert summarize_problems([f'p{i}' for i in range(count)]) == expected


def test_assess_chain_reports_the_most_severe_status():
    chain = make_chain(intermediate_key='p256', leaf_key='rsa1024')

    assessment = assess_chain(describe_chain([cert for cert, _ in chain]), public_trust=True, served=True)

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
    # A repeated certificate is reported once.
    leaf, intermediate, _ = make_chain(intermediate_signature='sha1')
    path = write_bundle(tmp_path / 'bundle.pem', [leaf[0], intermediate[0], intermediate[0]])
    check = TLSCheck(
        'tls', {}, [{'local_cert_path': path, 'tls_validate_hostname': False, 'check_chain_algorithms': enabled}]
    )

    check.check(None)

    aggregator.assert_service_check(
        SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.CRITICAL, tags=check._tags, count=expected_count
    )
    assert all(sc.message.count('sha1') == 1 for sc in aggregator.service_checks(SERVICE_CHECK_CHAIN_ALGORITHMS))


def test_local_bundle_skips_p256_ca_rule(tmp_path: Path, aggregator: AggregatorStub):
    # A local file is not tied to the system trust store, so the browser rule for public chains does not apply.
    leaf, intermediate, _ = make_chain(intermediate_key='p256')
    path = write_bundle(tmp_path / 'bundle.pem', [leaf[0], intermediate[0]])
    check = TLSCheck('tls', {}, [{'local_cert_path': path, 'tls_validate_hostname': False}])

    check.check(None)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.OK, tags=check._tags, count=1)


def test_local_unreadable_chain(tmp_path: Path, mocker: MockerFixture, aggregator: AggregatorStub):
    # A chain that cannot be read reports UNKNOWN rather than no data, which looks like the option is off.
    leaf, _, _ = make_chain()
    path = write_bundle(tmp_path / 'bundle.pem', [leaf[0]])
    mocker.patch('datadog_checks.tls.tls.describe_chain', side_effect=ValueError('malformed certificate'))
    check = TLSCheck('tls', {}, [{'local_cert_path': path, 'tls_validate_hostname': False}])

    check.check(None)

    aggregator.assert_service_check(
        SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.UNKNOWN, message='malformed certificate', count=1
    )


@pytest.mark.parametrize(
    'enabled, expected_count',
    [pytest.param(True, 1, id='enabled'), pytest.param(False, 0, id='disabled')],
)
def test_local_bundle_with_unparsable_certificate(
    tmp_path: Path, aggregator: AggregatorStub, enabled: bool, expected_count: int
):
    # A leaf-only verdict would hide the SHA-1 intermediate after the corrupt block.
    leaf, intermediate, _ = make_chain(intermediate_signature='sha1')
    corrupt = b'-----BEGIN CERTIFICATE-----\nbm90IGEgY2VydGlmaWNhdGU=\n-----END CERTIFICATE-----\n'
    path = tmp_path / 'bundle.pem'
    path.write_bytes(
        leaf[0].public_bytes(serialization.Encoding.PEM)
        + corrupt
        + intermediate[0].public_bytes(serialization.Encoding.PEM)
    )
    check = TLSCheck(
        'tls',
        {},
        [{'local_cert_path': str(path), 'tls_validate_hostname': False, 'check_chain_algorithms': enabled}],
    )

    check.check(None)

    if enabled:
        aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.UNKNOWN, tags=check._tags)
    # Disabled, the failure path sends nothing at all.
    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, count=expected_count)


@pytest.mark.parametrize(
    'leaf_key, expected_status',
    [pytest.param('rsa2048', TLSCheck.OK, id='strong'), pytest.param('rsa1024', TLSCheck.CRITICAL, id='weak')],
)
def test_local_der_certificate(tmp_path: Path, aggregator: AggregatorStub, leaf_key: str, expected_status: int):
    # A DER file holds one certificate, which is assessed on its own rather than parsed as a PEM bundle.
    leaf = make_chain(leaf_key=leaf_key)[0]
    path = tmp_path / 'leaf.der'
    path.write_bytes(leaf[0].public_bytes(serialization.Encoding.DER))
    check = TLSCheck('tls', {}, [{'local_cert_path': str(path), 'tls_validate_hostname': False}])

    check.check(None)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=expected_status, tags=check._tags, count=1)


def test_local_lone_self_signed_root_signature_is_not_judged(tmp_path: Path, aggregator: AggregatorStub):
    # A local file pointing at an internal root, for example to track its expiry, is not served to clients.
    root = make_certificate('Test Root', 'rsa2048', signature='sha1')
    path = write_bundle(tmp_path / 'root.pem', [root[0]])
    check = TLSCheck('tls', {}, [{'local_cert_path': path, 'tls_validate_hostname': False}])

    check.check(None)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.OK, tags=check._tags, count=1)


def test_local_bundle_with_unreadable_public_key(tmp_path: Path, aggregator: AggregatorStub):
    # An unassessed key must not pass as OK. An unknown curve OID makes the key unreadable.
    leaf, intermediate, _ = make_chain(intermediate_key='p256')
    secp256r1 = bytes.fromhex('06082a8648ce3d030107')
    der = intermediate[0].public_bytes(serialization.Encoding.DER).replace(secp256r1, secp256r1[:-1] + b'\x7f')
    unreadable = x509.load_der_x509_certificate(der)
    path = write_bundle(tmp_path / 'bundle.pem', [leaf[0], unreadable])
    check = TLSCheck('tls', {}, [{'local_cert_path': path, 'tls_validate_hostname': False}])

    check.check(None)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.UNKNOWN, tags=check._tags, count=1)


def test_remote_chain_with_unparsable_certificate(mocker: MockerFixture, aggregator: AggregatorStub):
    leaf, _, _ = make_chain()
    der = leaf[0].public_bytes(serialization.Encoding.DER)
    check = TLSCheck('tls', {}, [{'server': 'localhost'}])
    remote = check.checker
    mocker.patch.object(remote, '_get_connection', return_value=mocker.MagicMock())
    mocker.patch.object(
        remote, '_get_cert_and_protocol_version', return_value=(leaf[0], 'TLSv1.3', [der, b'not a certificate'])
    )
    mocker.patch.object(check, 'validate_certificate')

    check.check(None)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.UNKNOWN, tags=check._tags, count=1)


def make_server_context(tmp_path: Path, leaf: Credentials, sent: list[x509.Certificate]) -> ssl.SSLContext:
    """Return a server context presenting `sent`, which starts with the leaf certificate."""
    chain_path = write_bundle(tmp_path / 'chain.pem', sent)
    key_path = tmp_path / 'leaf.key'
    key_path.write_bytes(
        leaf[1].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # Let the server present weak certificates, so the client side decides what to do with them.
    server_context.set_ciphers('DEFAULT:@SECLEVEL=0')
    server_context.load_cert_chain(str(chain_path), str(key_path))
    return server_context


def serve_and_check(check: TLSCheck, server_context: ssl.SSLContext, mocker: MockerFixture) -> None:
    """Run a check against a real TLS server."""

    def accept(server_socket: socket.socket) -> None:
        # The client may reject the handshake; the server side does not need to succeed.
        with suppress(ssl.SSLError, OSError), server_context.wrap_socket(server_socket, server_side=True):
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
    'trust, trusted, root_key, extra, expected_status',
    [
        # The P-256 root is only known from the system trust store, through the verified chain.
        pytest.param('system', True, 'p256', None, TLSCheck.WARNING, id='verified-system-trust-store'),
        # The handshake honors the higher-priority verification override, and so does the scoping.
        pytest.param('system-override', True, 'p256', None, TLSCheck.WARNING, id='verified-tls-context-override'),
        # A configured CA certificate is a private PKI, which the browser P-256 rule does not cover.
        pytest.param('ca_cert', True, 'p256', None, TLSCheck.OK, id='verified-configured-ca'),
        # A stale P-256 CA the server sends off the verified path does not affect clients.
        pytest.param('system', True, 'rsa2048', 'stale', TLSCheck.OK, id='verified-ignores-stale-extra'),
        # With verification disabled, nothing establishes public trust, so even a sent P-256 root is not flagged.
        pytest.param('none', True, 'p256', 'root', TLSCheck.OK, id='unverified'),
        # A failed validation reports UNKNOWN rather than no data.
        pytest.param('ca_cert', False, 'p256', None, TLSCheck.UNKNOWN, id='validation-failed'),
    ],
)
def test_remote_chain(
    tmp_path: Path,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    aggregator: AggregatorStub,
    trust: str,
    trusted: bool,
    root_key: str,
    extra: str | None,
    expected_status: int,
):
    leaf, intermediate, root = make_chain(root_key=root_key)
    # An unrelated root makes validation fail.
    trusted_root = root if trusted else make_certificate('Other Root', 'rsa2048')
    root_path = write_bundle(tmp_path / 'root.pem', [trusted_root[0]])
    extras = {None: [], 'root': [root[0]], 'stale': [make_certificate('Stale CA', 'p256')[0]]}[extra]
    server_context = make_server_context(tmp_path, leaf, [leaf[0], intermediate[0], *extras])
    if trust.startswith('system'):
        # OpenSSL reads the default trust store from this variable.
        monkeypatch.setenv('SSL_CERT_FILE', root_path)
        instance = {'server': 'localhost'}
        if trust == 'system-override':
            instance.update({'tls_verify': False, '_tls_context_tls_verify': True})
    elif trust == 'ca_cert':
        instance = {'server': 'localhost', 'tls_ca_cert': root_path}
    else:
        instance = {'server': 'localhost', 'tls_verify': False}
    check = TLSCheck('tls', {}, [instance])

    serve_and_check(check, server_context, mocker)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=expected_status, tags=check._tags, count=1)


@pytest.mark.parametrize('weak', ['leaf', 'intermediate'])
@pytest.mark.parametrize(
    'tls_verify, expected_status',
    [
        # OpenSSL rejects the weak key during verification, before this check can assess the chain.
        pytest.param(True, TLSCheck.UNKNOWN, id='verified'),
        pytest.param(False, TLSCheck.CRITICAL, id='unverified'),
    ],
)
def test_remote_weak_key(
    tmp_path: Path,
    mocker: MockerFixture,
    aggregator: AggregatorStub,
    weak: str,
    tls_verify: bool,
    expected_status: int,
):
    leaf, intermediate, root = make_chain(**{f'{weak}_key': 'rsa1024'})
    root_path = write_bundle(tmp_path / 'root.pem', [root[0]])
    server_context = make_server_context(tmp_path, leaf, [leaf[0], intermediate[0]])
    instance = (
        {'server': 'localhost', 'tls_ca_cert': root_path}
        if tls_verify
        else {'server': 'localhost', 'tls_verify': False}
    )
    check = TLSCheck('tls', {}, [instance])

    serve_and_check(check, server_context, mocker)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=expected_status, tags=check._tags, count=1)
    [chain_status] = aggregator.service_checks(SERVICE_CHECK_CHAIN_ALGORITHMS)
    if tls_verify:
        # The UNKNOWN status carries OpenSSL's reason, and `tls.cert_validation` alerts.
        assert 'too weak' in chain_status.message
        aggregator.assert_service_check(SERVICE_CHECK_VALIDATION, status=TLSCheck.CRITICAL, count=1)
    else:
        assert '1024-bit RSA key' in chain_status.message


def make_sent_chain(case: str) -> tuple[Credentials, list[x509.Certificate]]:
    if case == 'self-signed-sha1':
        served = make_certificate('localhost', 'rsa2048', ca=False, signature='sha1')
        return served, [served[0]]
    leaf, intermediate, _ = make_chain(intermediate_signature='sha1')
    return leaf, [leaf[0], intermediate[0], intermediate[0]]


@pytest.mark.parametrize(
    'case, ca_cert',
    [
        # A self-signed certificate the endpoint presents is what clients verify, so its signature is judged.
        pytest.param('self-signed-sha1', False, id='served-self-signed-sha1'),
        pytest.param('self-signed-sha1', True, id='served-self-signed-sha1-with-ca-cert'),
        # A certificate the server sends twice is reported once.
        pytest.param('repeated-weak-intermediate', False, id='repeated-weak-intermediate'),
    ],
)
def test_remote_unverified_sent_chain(
    tmp_path: Path, mocker: MockerFixture, aggregator: AggregatorStub, case: str, ca_cert: bool
):
    # Verification is off so OpenSSL does not reject the weak signature before this check sees it.
    served, sent = make_sent_chain(case)
    server_context = make_server_context(tmp_path, served, sent)
    instance = {'server': 'localhost', 'tls_verify': False}
    if ca_cert:
        instance['tls_ca_cert'] = write_bundle(tmp_path / 'ca.pem', [sent[-1]])
    check = TLSCheck('tls', {}, [instance])

    serve_and_check(check, server_context, mocker)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.CRITICAL, tags=check._tags, count=1)
    [chain_status] = aggregator.service_checks(SERVICE_CHECK_CHAIN_ALGORITHMS)
    assert chain_status.message.count('sha1WithRSAEncryption') == 1


def test_remote_chain_retrieval_failure(tmp_path: Path, mocker: MockerFixture, aggregator: AggregatorStub):
    # A leaf-only verdict would report OK and hide the SHA-1 intermediate the server sent.
    leaf, intermediate, _ = make_chain(intermediate_signature='sha1')
    server_context = make_server_context(tmp_path, leaf, [leaf[0], intermediate[0]])
    mocker.patch.object(ssl.SSLSocket, 'get_unverified_chain', side_effect=AttributeError('get_unverified_chain'))
    check = TLSCheck('tls', {}, [{'server': 'localhost', 'tls_verify': False}])

    serve_and_check(check, server_context, mocker)

    aggregator.assert_service_check(
        SERVICE_CHECK_CHAIN_ALGORITHMS,
        status=TLSCheck.UNKNOWN,
        tags=check._tags,
        message=(
            'Could not assess the certificate chain: unable to retrieve the certificate chain: get_unverified_chain'
        ),
        count=1,
    )


def test_remote_connection_failure(mocker: MockerFixture, aggregator: AggregatorStub):
    # No certificate is retrieved, so the chain status says so rather than going silent.
    check = TLSCheck('tls', {}, [{'server': 'localhost'}])
    mocker.patch.object(check.checker, '_get_connection', return_value=None)

    check.check(None)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, status=TLSCheck.UNKNOWN, tags=check._tags, count=1)


def test_remote_validation_failed_disabled(tmp_path: Path, mocker: MockerFixture, aggregator: AggregatorStub):
    # Disabled, the failed-validation path sends nothing at all, not even UNKNOWN.
    leaf, intermediate, _ = make_chain()
    other_root = write_bundle(tmp_path / 'root.pem', [make_certificate('Other Root', 'rsa2048')[0]])
    server_context = make_server_context(tmp_path, leaf, [leaf[0], intermediate[0]])
    check = TLSCheck('tls', {}, [{'server': 'localhost', 'tls_ca_cert': other_root, 'check_chain_algorithms': False}])

    serve_and_check(check, server_context, mocker)

    aggregator.assert_service_check(SERVICE_CHECK_CHAIN_ALGORITHMS, count=0)
