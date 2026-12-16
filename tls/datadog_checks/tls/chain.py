# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Classify the public key and signature algorithms of a certificate chain.

Browsers and operating systems reject public TLS chains that use some algorithms:

- SHA-1 and MD5 signatures, and RSA keys under 2048 bits, are already rejected.
- Starting 2027-03-15, Chrome, Edge, Firefox, and Apple platforms reject chains in which any CA
  certificate has an ECDSA P-256 key. Leaf keys are exempt.
  See https://groups.google.com/a/ccadb.org/g/public/c/E4M_IG6VT_o
"""

from dataclasses import dataclass
from hashlib import sha256

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa

from datadog_checks.base.constants import ServiceCheck

LEAF = 'leaf'
INTERMEDIATE = 'intermediate'
ROOT = 'root'

MIN_RSA_KEY_SIZE = 2048
P256_CA_CUTOFF_DATE = '2027-03-15'

MAX_LISTED_PROBLEMS = 5

WEAK_SIGNATURE_HASHES = {'md5', 'sha1'}
# cryptography cannot name the hashes of these legacy algorithms, so match their OIDs directly.
WEAK_SIGNATURE_OIDS = {
    '1.2.840.113549.1.1.2',  # md2WithRSAEncryption
    '1.2.840.113549.1.1.3',  # md4WithRSAEncryption
}


@dataclass(frozen=True)
class CertificateAlgorithms:
    position: str
    subject: str
    key_type: str
    key_size: int | None
    curve: str | None
    signature_algorithm: str
    signature_oid: str
    signature_hash: str | None
    self_issued: bool

    def describe(self) -> str:
        key = self.key_type
        if self.curve:
            key = f'{key} {self.curve}'
        elif self.key_size:
            key = f'{key} {self.key_size}'
        return f'{self.position} {self.subject}: key {key}, signature {self.signature_algorithm}'


@dataclass(frozen=True)
class ChainAssessment:
    status: int
    problems: list[str]


def dedupe_der_chain(chain: list[bytes]) -> list[bytes]:
    """Drop repeated certificates from a DER chain, keeping the first occurrence of each."""
    seen = set()
    result = []
    for der in chain:
        digest = sha256(der).digest()
        if digest not in seen:
            seen.add(digest)
            result.append(der)
    return result


def describe_chain(certs: list[x509.Certificate]) -> list[CertificateAlgorithms]:
    """Describe each certificate. The first certificate is the leaf unless it is self-signed."""
    last = len(certs) - 1
    return [describe_certificate(cert, index == 0, index == last) for index, cert in enumerate(certs)]


def describe_certificate(cert: x509.Certificate, is_first: bool, is_last: bool = True) -> CertificateAlgorithms:
    self_issued = cert.subject == cert.issuer
    # A self-signed certificate is a trust anchor, so it is a root wherever it appears. A self-issued
    # certificate signed by another key, such as a key rollover certificate, is not.
    if self_issued and _is_self_signed(cert, is_last):
        position = ROOT
    elif is_first:
        position = LEAF
    else:
        position = INTERMEDIATE

    key_type, key_size, curve = _describe_public_key(cert)

    oid = cert.signature_algorithm_oid
    # cryptography names unregistered OIDs 'Unknown OID'.
    signature_algorithm = oid._name if oid._name != 'Unknown OID' else oid.dotted_string
    try:
        hash_algorithm = cert.signature_hash_algorithm
        signature_hash = hash_algorithm.name if hash_algorithm else None
    except UnsupportedAlgorithm:
        signature_hash = None

    return CertificateAlgorithms(
        position=position,
        subject=cert.subject.rfc4514_string(),
        key_type=key_type,
        key_size=key_size,
        curve=curve,
        signature_algorithm=signature_algorithm,
        signature_oid=oid.dotted_string,
        signature_hash=signature_hash,
        self_issued=self_issued,
    )


def _is_self_signed(cert: x509.Certificate, is_last: bool) -> bool:
    """Return whether a self-issued certificate is signed by its own key, as opposed to a key rollover."""
    try:
        cert.verify_directly_issued_by(cert)
    except InvalidSignature:
        return False
    except Exception:
        # cryptography cannot verify some signature algorithms, notably the weak ones this check flags,
        # so fall back to the key identifiers: a rollover certificate names a different issuing key.
        # Without an authority key identifier, only the end of the chain, where a trust anchor sits,
        # is taken as self-signed, so a weak mid-chain certificate is still judged.
        names_own_key = _authority_key_matches_subject(cert)
        return names_own_key if names_own_key is not None else is_last
    return True


def _authority_key_matches_subject(cert: x509.Certificate) -> bool | None:
    """Compare the authority and subject key identifiers, or return None when there is no authority one."""
    try:
        authority_key_id = cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier
    except x509.ExtensionNotFound:
        return None
    if authority_key_id is None:
        return None
    try:
        subject_key_id = cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest
    except x509.ExtensionNotFound:
        try:
            subject_key_id = x509.SubjectKeyIdentifier.from_public_key(cert.public_key()).digest
        except Exception:
            return None
    return authority_key_id == subject_key_id


def _describe_public_key(cert: x509.Certificate) -> tuple[str, int | None, str | None]:
    # A key that cannot be read raises, so the chain is reported UNKNOWN rather than passing unassessed.
    key = cert.public_key()

    if isinstance(key, rsa.RSAPublicKey):
        return 'rsa', key.key_size, None
    if isinstance(key, ec.EllipticCurvePublicKey):
        return 'ecdsa', key.key_size, key.curve.name
    if isinstance(key, ed25519.Ed25519PublicKey):
        return 'ed25519', None, None
    if isinstance(key, ed448.Ed448PublicKey):
        return 'ed448', None, None
    if isinstance(key, dsa.DSAPublicKey):
        return 'dsa', key.key_size, None
    return 'unknown', None, None


def assess_chain(
    described: list[CertificateAlgorithms], *, public_trust: bool = True, served: bool = True
) -> ChainAssessment:
    """Find algorithms that browsers reject or will reject.

    The ECDSA P-256 CA rule only applies to publicly trusted chains (`public_trust`): the browser
    policy behind it does not cover private PKIs. The other rules apply to every chain.

    A root's self-signature is not judged: trust in it comes from the trust store, not from its
    self-signature. The exception is a first certificate an endpoint presents (`served`): its
    signature is what a client verifies, so it is judged even when it is self-signed. A local file
    is not served, so a lone root there, such as one tracked for expiry, keeps the exemption.
    """
    status = ServiceCheck.OK
    problems = []

    for index, cert in enumerate(described):
        weak_signature = cert.signature_hash in WEAK_SIGNATURE_HASHES or cert.signature_oid in WEAK_SIGNATURE_OIDS
        if weak_signature and not (cert.position == ROOT and (index > 0 or not served)):
            status = max(status, ServiceCheck.CRITICAL)
            problems.append(f'{cert.position} {cert.subject} is signed with {cert.signature_algorithm}')

        if cert.key_type == 'rsa' and cert.key_size is not None and cert.key_size < MIN_RSA_KEY_SIZE:
            status = max(status, ServiceCheck.CRITICAL)
            problems.append(f'{cert.position} {cert.subject} has a {cert.key_size}-bit RSA key')

        if public_trust and cert.position != LEAF and cert.curve == 'secp256r1':
            status = max(status, ServiceCheck.WARNING)
            problems.append(
                f'{cert.position} {cert.subject} has an ECDSA P-256 key; browsers reject P-256 CA keys '
                f'starting {P256_CA_CUTOFF_DATE}'
            )

    return ChainAssessment(status=status, problems=problems)


def summarize_problems(problems: list[str], limit: int = MAX_LISTED_PROBLEMS) -> str:
    """Join problems for a status message, listing at most `limit` so long chains stay readable."""
    summary = '; '.join(problems[:limit])
    if len(problems) > limit:
        summary += f'; and {len(problems) - limit} more'
    return summary
