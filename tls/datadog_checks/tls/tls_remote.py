# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections import ChainMap
from hashlib import sha256
from os.path import expanduser
from pathlib import Path
from ssl import CERT_NONE, PROTOCOL_TLS_CLIENT, SSLContext, SSLSocket
from struct import pack, unpack

from cryptography.x509.base import load_der_x509_certificate
from cryptography.x509.extensions import ExtensionNotFound
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

from datadog_checks.base import ConfigurationError, is_affirmative
from datadog_checks.base.log import get_check_logger
from datadog_checks.base.utils.http import create_ssl_context
from datadog_checks.base.utils.time import get_timestamp

from .chain import dedupe_der_chain
from .const import SERVICE_CHECK_CAN_CONNECT, SERVICE_CHECK_EXPIRATION, SERVICE_CHECK_VALIDATION

try:
    from datadog_checks.base.utils.http import fetch_intermediate_cert
except ImportError:
    fetch_intermediate_cert = None


DEFAULT_AIA_CHASING_MAX_DEPTH = 5


class ClientCertificateError(Exception):
    pass


class TLSRemoteCheck(object):
    def __init__(self, agent_check):
        self.agent_check = agent_check
        self.log = get_check_logger()
        self.log.debug('Selecting remote connection for method of collection')
        self.agent_check._tags.append('server_hostname:{}'.format(self.agent_check._server_hostname))
        self.agent_check._tags.append('server:{}'.format(self.agent_check._server))
        self.agent_check._tags.append('port:{}'.format(self.agent_check._port))

        self._fetch_intermediate_certs = is_affirmative(
            self.agent_check.instance.get(
                'fetch_intermediate_certs', self.agent_check.init_config.get('fetch_intermediate_certs', False)
            )
        )
        self._intermediate_cert_refresh_interval = (
            # Convert minutes to seconds
            float(self.agent_check.instance.get('intermediate_cert_refresh_interval', 60)) * 60
        )
        self._loaded_tls_state = None
        self._tls_context_initialized = False
        self._discovery_context = None
        self._discovery_fingerprint = None

        # Resolve the credential options owned by this integration, including the base API's
        # higher-priority TLS options. Explicit modern values (even None) override legacy ones.
        instance = self.agent_check.instance
        self._client_cert = instance.get('_tls_context_tls_cert', instance.get('tls_cert', instance.get('cert')))
        self._client_key = instance.get(
            '_tls_context_tls_private_key', instance.get('tls_private_key', instance.get('private_key'))
        )
        self._ca_cert = instance.get('_tls_context_tls_ca_cert', instance.get('tls_ca_cert', instance.get('ca_cert')))
        # Whether the last handshake verified the peer, read from the context it used.
        self._handshake_verified = False
        # Why the last handshake failed, for the chain algorithms status.
        self._handshake_error: str | None = None
        # Why the last handshake's certificate chain could not be retrieved.
        self._chain_error: str | None = None
        self._client_password = instance.get(
            '_tls_context_tls_private_key_password', instance.get('tls_private_key_password')
        )

    def _credential_fingerprint(self) -> tuple[bytes, ...]:
        if not self._client_cert:
            return ()
        fingerprints = []
        for path in (self._client_cert, self._client_key):
            if not path:
                continue
            try:
                fingerprints.append(sha256(Path(expanduser(path)).read_bytes()).digest())
            except OSError as e:
                raise ClientCertificateError(f'Failed to load client certificate from {path}: {e}') from e
        return tuple(fingerprints)

    def _get_tls_context(self) -> SSLContext:
        fingerprint = self._credential_fingerprint()
        state = (fingerprint, frozenset(self.agent_check._intermediate_cert_cache))
        if state == self._loaded_tls_state:
            return self.agent_check.get_tls_context()

        # Only publish a successful load. A failed or concurrent rotation must be retried,
        # even if the next run restores the exact previous bytes.
        self._loaded_tls_state = None
        # Use the public API to build trust without its lenient client-certificate loader.
        # Cover modern, legacy and higher-priority names so credentials are loaded exactly once.
        # Overrides only apply when the base wrapper is first created; refresh reuses its captured
        # config. This method must remain the check's first caller of get_tls_context.
        context = self.agent_check.get_tls_context(
            refresh=self._tls_context_initialized,
            overrides={'tls_cert': None, 'cert': None, '_tls_context_tls_cert': None},
        )
        self._tls_context_initialized = True
        # The base loader can swallow a missing CA file. Do not cache that incomplete context:
        # retry on the next run even when only the CA bundle (not the client credentials) is restored.
        # CA directories load lazily during handshakes, and disabled verification needs no CA trust.
        if (
            context.verify_mode != CERT_NONE
            and self._ca_cert
            and not Path(expanduser(self._ca_cert)).is_dir()
            and not context.cert_store_stats()['x509']
        ):
            raise ClientCertificateError(f'Failed to load CA certificate from {self._ca_cert}: no certificates loaded')
        self._load_client_certificate(context, fingerprint)
        for intermediate_cert in self.agent_check._intermediate_cert_cache.values():
            context.load_verify_locations(cadata=intermediate_cert)
        self._loaded_tls_state = state
        return context

    def _load_client_certificate(self, context: SSLContext, fingerprint: tuple[bytes, ...]) -> None:
        if self._client_cert:
            try:
                context.load_cert_chain(
                    expanduser(self._client_cert),
                    keyfile=expanduser(self._client_key) if self._client_key else None,
                    password=self._client_password,
                )
                if self._credential_fingerprint() != fingerprint:
                    raise ValueError('Client credentials changed while loading; retrying on the next check')
            except ClientCertificateError:
                raise
            except Exception as e:
                raise ClientCertificateError(f'Failed to load client certificate from {self._client_cert}: {e}') from e

    def _get_discovery_context(self) -> SSLContext:
        fingerprint = self._credential_fingerprint()
        if self._discovery_context is None or fingerprint != self._discovery_fingerprint:
            context = create_ssl_context(
                ChainMap(
                    {'tls_verify': False, 'tls_cert': None, 'tls_private_key': None, 'tls_private_key_password': None},
                    self.agent_check.http.tls_config,
                )
            )
            self._load_client_certificate(context, fingerprint)
            self._discovery_context = context
            self._discovery_fingerprint = fingerprint
        return self._discovery_context

    def check(self):
        if not self.agent_check._server:
            raise ConfigurationError('You must specify `server` in your configuration file.')

        self._expire_intermediate_certs()
        if self._fetch_intermediate_certs:
            self.fetch_intermediate_certs()

        sock = self._get_connection()
        cert, protocol_version, chain_der = self._get_cert_and_protocol_version(sock)

        self.agent_check.check_protocol_version(protocol_version)
        self.agent_check.validate_certificate(cert)
        self.agent_check.check_age(cert)
        if cert is not None:
            try:
                chain = [load_der_x509_certificate(der) for der in chain_der]
            except Exception as e:
                # A leaf-only verdict would hide problems in the certificates that failed to parse.
                self.log.debug('Error while deserializing the certificate chain: %s', e)
                self.agent_check.report_chain_algorithms_unknown('unable to parse the certificate chain: {}'.format(e))
            else:
                if self._chain_error:
                    # As with parse failures, a leaf-only verdict would hide the rest of the chain.
                    self.agent_check.report_chain_algorithms_unknown(self._chain_error)
                else:
                    self.agent_check.check_chain_algorithms(
                        chain, public_trust=self._uses_system_trust_store(), served=True
                    )
        elif sock is None:
            self.agent_check.report_chain_algorithms_unknown(
                'could not connect, see `{}`'.format(SERVICE_CHECK_CAN_CONNECT)
            )
        else:
            # The handshake or parsing failed, so `tls.cert_validation` is CRITICAL. With verification on,
            # this includes OpenSSL rejecting weak keys and digests before this check can assess them.
            reason = None
            if self._handshake_error:
                reason = '{}, see `{}`'.format(self._handshake_error, SERVICE_CHECK_VALIDATION)
            self.agent_check.report_chain_algorithms_unknown(reason)

    def _uses_system_trust_store(self) -> bool:
        """Whether the chain was verified against the system trust store, so it is a public chain.

        A configured CA certificate means a private PKI, and disabled verification trusts nothing; the
        browser P-256 rule covers neither. Verification is read from the handshake's own context, which
        honors overrides such as `_tls_context_tls_verify`.
        """
        return self._handshake_verified and not self._ca_cert

    def _get_cert_and_protocol_version(self, sock):
        cert = None
        protocol_version = None
        chain_der = []
        self._handshake_verified = False
        self._handshake_error = None
        self._chain_error = None
        if sock is None:
            self.log.debug("Could not validate certificate because there is no connection")
            return cert, protocol_version, chain_der
        # Get the cert & TLS version from the connection
        with sock:
            self.log.debug('Getting cert and TLS protocol version')
            try:
                context = self._get_tls_context()
                with context.wrap_socket(sock, server_hostname=self.agent_check._server_hostname) as secure_sock:
                    self._handshake_verified = context.verify_mode != CERT_NONE
                    protocol_version = secure_sock.version()
                    der_cert = secure_sock.getpeercert(binary_form=True)
                    self.log.debug('Received serialized peer certificate and TLS protocol version %s', protocol_version)
                    chain_der = self._get_chain_der(secure_sock, context, der_cert)
            except ClientCertificateError as e:
                self._handshake_error = str(e)
                self.agent_check.service_check(
                    SERVICE_CHECK_VALIDATION, self.agent_check.CRITICAL, tags=self.agent_check._tags, message=str(e)
                )
                return cert, protocol_version, chain_der
            except Exception as e:
                # https://docs.python.org/3/library/ssl.html#ssl.SSLCertVerificationError
                err_code = getattr(e, 'verify_code', None)
                message = getattr(e, 'verify_message', str(e))
                self._handshake_error = message
                self.log.debug('Error occurred while getting cert and TLS version from connection: %s', str(e))
                self.agent_check.service_check(
                    SERVICE_CHECK_VALIDATION, self.agent_check.CRITICAL, tags=self.agent_check._tags, message=message
                )

                # There's no sane way to tell it to not validate just the expiration
                # This only works on Python 3.7+, see: https://bugs.python.org/issue28182
                # https://github.com/openssl/openssl/blob/0b45d8eec051fd9816b6bf46a975fa461ffc983d/include/openssl/x509_vfy.h#L109
                if err_code == 10:
                    self.agent_check.service_check(
                        SERVICE_CHECK_EXPIRATION,
                        self.agent_check.CRITICAL,
                        tags=self.agent_check._tags,
                        message='Certificate has expired',
                    )
                self.log.debug('Returning cert %s and protocol version %s', cert, protocol_version)
                return cert, protocol_version, chain_der

        # Load https://cryptography.io/en/latest/x509/reference/#cryptography.x509.Certificate
        try:
            self.log.debug('Deserializing peer certificate')
            cert = load_der_x509_certificate(der_cert)
            self.log.debug('Deserialized peer certificate: %s', cert)
            return cert, protocol_version, chain_der
        except Exception as e:
            self.log.debug('Error while deserializing peer certificate: %s', str(e))
            self._handshake_error = 'unable to parse the certificate: {}'.format(e)
            self.agent_check.service_check(
                SERVICE_CHECK_VALIDATION,
                self.agent_check.CRITICAL,
                tags=self.agent_check._tags,
                message='Unable to parse the certificate: {}'.format(e),
            )
            self.log.debug('Returning cert %s and protocol version %s', cert, protocol_version)
            return cert, protocol_version, chain_der

    def _get_chain_der(self, secure_sock: SSLSocket, context: SSLContext, der_cert: bytes) -> list[bytes]:
        """Return the verified chain when the handshake verified the peer, otherwise the chain the server sent.

        The verified chain is the path clients trust, including the trust store root, which servers usually
        do not send. Extra certificates the server sends off that path, such as stale intermediates, do not
        affect clients, so they are not assessed. With verification disabled, OpenSSL returns the
        unverified chain as the verified one, so the sent chain is used directly.
        """
        if not self.agent_check._check_chain_algorithms:
            return []
        try:
            if context.verify_mode != CERT_NONE:
                chain = secure_sock.get_verified_chain()
            else:
                chain = secure_sock.get_unverified_chain()
        except Exception as e:
            self.log.debug('Could not get the certificate chain: %s', e)
            self._chain_error = 'unable to retrieve the certificate chain: {}'.format(e)
            return []
        return dedupe_der_chain(chain or [der_cert])

    def _get_connection(self):
        try:
            self.log.debug('Checking that TLS service check can connect')
            sock = self.agent_check.create_connection()
            if self.agent_check._start_tls:
                self._switch_starttls(sock)
        except Exception as e:
            self.log.debug('Error occurred while connecting to socket: %s', str(e))
            self.agent_check.service_check(
                SERVICE_CHECK_CAN_CONNECT, self.agent_check.CRITICAL, tags=self.agent_check._tags, message=str(e)
            )
            return
        else:
            self.log.debug('TLS check able to connect')
            self.agent_check.service_check(SERVICE_CHECK_CAN_CONNECT, self.agent_check.OK, tags=self.agent_check._tags)
        return sock

    def _switch_starttls(self, sock):
        protocol = self.agent_check._start_tls
        if protocol == "postgres":
            self.log.debug('Switching connection to encrypted for %s protocol', protocol)
            version_ssl = pack('!I', 1234 << 16 | 5679)
            length = pack('!I', 8)
            packet = length + version_ssl

            sock.sendall(packet)
            data = self._read_n_bytes_from_socket(sock, 1)
            if data != b'S':
                raise Exception('Postgres endpoint does not support TLS')
        elif protocol == "mysql":
            self.log.debug('Switching connection to encrypted for %s protocol', protocol)
            cap_protocol_41 = 1 << 9
            cap_ssl = 1 << 11
            cap_secure_connection = 1 << 15
            capabilities = cap_protocol_41 | cap_ssl | cap_secure_connection
            max_packet_len = 2**24 - 1
            charset_id = 8  # latin1
            # Form Protocol::SSLRequest packet
            data_init = pack("<iIB23s", capabilities, max_packet_len, charset_id, b"")
            # Form Mysql Protocol::Packet
            packet_len = pack("<I", len(data_init))[:3]
            packet_seq = pack("<B", 1)
            packet = packet_len + packet_seq + data_init
            # Read 4 bytes of header to get packet length
            packet_header = self._read_n_bytes_from_socket(sock, 4)
            btrl, btrh, packet_number = unpack("<HBB", packet_header)
            bytes_to_read = btrl + (btrh << 16)
            # Read Mysql welcome message
            data = self._read_n_bytes_from_socket(sock, bytes_to_read)
            sock.sendall(packet)
        else:
            raise Exception('Unsupported starttls protocol: ' + protocol)

    def _read_n_bytes_from_socket(self, sock, n):
        buf = bytearray(n)
        view = memoryview(buf)
        while n:
            nbytes = sock.recv_into(view, n)
            view = view[nbytes:]  # slicing views is cheap
            n -= nbytes
        return buf

    def fetch_intermediate_certs(self):
        # TODO: prefer stdlib implementation when available, see https://bugs.python.org/issue18617
        try:
            sock = self.agent_check.create_connection()
            if self.agent_check._start_tls:
                self._switch_starttls(sock)
        except Exception as e:
            self.log.error('Error occurred while connecting to socket to discover intermediate certificates: %s', e)
            return

        with sock:
            try:
                context = self._get_discovery_context()

                with context.wrap_socket(sock, server_hostname=self.agent_check._server_hostname) as secure_sock:
                    der_cert = secure_sock.getpeercert(binary_form=True)
                    protocol_version = secure_sock.version()
                    if protocol_version and protocol_version not in self.agent_check.allowed_versions:
                        self.log.warning(
                            'Protocol version not allowed for intermediate certificates: %s', protocol_version
                        )
            except Exception as e:
                self.log.error('Error occurred while getting cert to discover intermediate certificates: %s', e)
                return

        self.load_intermediate_certs(der_cert)

    def _expire_intermediate_certs(self) -> None:
        now = get_timestamp()
        for uri, (access_time, _) in list(self.agent_check._intermediate_cert_uri_cache.items()):
            if now - access_time >= self._intermediate_cert_refresh_interval:
                del self.agent_check._intermediate_cert_uri_cache[uri]
        active_ids = {cert_id for _, cert_id in self.agent_check._intermediate_cert_uri_cache.values()}
        for cert_id in list(self.agent_check._intermediate_cert_cache):
            if cert_id not in active_ids:
                del self.agent_check._intermediate_cert_cache[cert_id]

    def load_intermediate_certs(self, der_cert, max_depth=None):
        # https://tools.ietf.org/html/rfc3280#section-4.2.2.1
        # https://tools.ietf.org/html/rfc5280#section-5.2.7
        if max_depth is None:
            self._expire_intermediate_certs()
            max_depth = DEFAULT_AIA_CHASING_MAX_DEPTH
        if max_depth <= 0:
            return
        if fetch_intermediate_cert is None:
            self.log.error(
                'Skipping intermediate certificate discovery because the installed base package does not support '
                'credential-free AIA fetching'
            )
            return

        try:
            cert = load_der_x509_certificate(der_cert)
        except Exception as e:
            self.log.error('Error while deserializing peer certificate to discover intermediate certificates: %s', e)
            return

        try:
            authority_information_access = cert.extensions.get_extension_for_oid(
                ExtensionOID.AUTHORITY_INFORMATION_ACCESS
            )
        except ExtensionNotFound:
            self.log.debug(
                'No Authority Information Access extension found, skipping discovery of intermediate certificates'
            )
            return

        for access_description in authority_information_access.value:
            if access_description.access_method != AuthorityInformationAccessOID.CA_ISSUERS:
                continue

            uri = access_description.access_location.value
            if uri in self.agent_check._intermediate_cert_uri_cache:
                _, cert_id = self.agent_check._intermediate_cert_uri_cache[uri]
                # An ancestor can expire before this URI. Keep chasing the cached chain
                # so its expired parents can be fetched again.
                self.load_intermediate_certs(self.agent_check._intermediate_cert_cache[cert_id], max_depth - 1)
                continue

            intermediate_cert = fetch_intermediate_cert(
                uri, self.log, self.agent_check.http.tls_config, self.agent_check.http.options
            )
            if intermediate_cert is None:
                continue
            access_time = get_timestamp()

            cert_id = sha256(intermediate_cert).digest()
            if cert_id not in self.agent_check._intermediate_cert_cache:
                try:
                    # Validate with OpenSSL before caching, without mutating the live trust store.
                    SSLContext(PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=intermediate_cert)
                except Exception as e:
                    self.log.error('Error loading intermediate certificate from `%s`: %s', uri, e)
                    continue
                self.agent_check._intermediate_cert_cache[cert_id] = intermediate_cert

            self.agent_check._intermediate_cert_uri_cache[uri] = (access_time, cert_id)
            self.load_intermediate_certs(intermediate_cert, max_depth - 1)
