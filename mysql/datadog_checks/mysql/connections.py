# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import configparser
import os
import ssl
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from typing import Any

import pymysql
import pymysql.optionfile

from datadog_checks.mysql.cursor import CommenterCursor

from .util import supports_explain_json_format_version

# PyMySQL client error codes indicating a broken or out-of-sync connection.
CONNECTION_ERROR_CODES = frozenset({2002, 2003, 2006, 2013, 2014})
ACCESS_DENIED_ERROR_CODE = 1045
DEFAULT_FILE_SSL_KEYS = ('ca', 'capath', 'cert', 'key', 'password', 'cipher')


def _defaults_file_selects_plain_socket(path: str) -> bool:
    """Return whether `path` configures a `[client] socket` with no `ssl-*` options."""
    parser = pymysql.optionfile.Parser()
    try:
        parser.read(os.path.expanduser(path))
    except (OSError, configparser.Error, UnicodeError):
        return False
    try:
        if not parser.get('client', 'socket'):
            return False
    except (configparser.NoSectionError, configparser.NoOptionError):
        return False
    for key in DEFAULT_FILE_SSL_KEYS:
        try:
            if parser.get('client', f'ssl-{key}'):
                return False
        except (configparser.NoSectionError, configparser.NoOptionError):
            continue
    return True


def is_connection_error(exc: Exception, conn: pymysql.connections.Connection | None = None) -> bool:
    if isinstance(exc, (pymysql.err.InterfaceError, OSError)):
        return True
    if conn is not None and not getattr(conn, 'open', True):
        return True
    if isinstance(exc, pymysql.err.OperationalError):
        code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
        if code in CONNECTION_ERROR_CODES:
            return True
    return False


class TokenProvider(ABC):
    """Provides a cached, self-refreshing token for managed authentication."""

    def __init__(self, *, skew_seconds: int = 60) -> None:
        self._skew = skew_seconds
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at: float = 0.0
        self._fetched_at: float = 0.0

    def get_token(self) -> str:
        with self._lock:
            now = time.time()
            if self._token is None or now >= self._expires_at - self._skew:
                token, expires_at = self._fetch_token()
                self._token = token
                self._expires_at = float(expires_at)
                self._fetched_at = now
            return self._token

    def invalidate(self, *, min_age_seconds: float = 60.0) -> None:
        """
        Drop the cached token so the next `get_token` fetches a new one.

        Tokens younger than `min_age_seconds` are kept, so a persistently rejected credential
        (for example a misconfigured IAM user) does not trigger a token fetch on every attempt.
        """
        with self._lock:
            if time.time() - self._fetched_at >= min_age_seconds:
                self._token = None

    @abstractmethod
    def _fetch_token(self) -> tuple[str, float]:
        """Return (token, expires_at_epoch_seconds)."""


class AWSTokenProvider(TokenProvider):
    """Token provider for AWS RDS IAM authentication."""

    TOKEN_TTL_SECONDS = 900  # 15 minutes

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        region: str | None = None,
        *,
        role_arn: str | None = None,
        skew_seconds: int = 60,
    ) -> None:
        super().__init__(skew_seconds=skew_seconds)
        self.host = host
        self.port = port
        self.username = username
        self.region = region
        self.role_arn = role_arn

    def _fetch_token(self) -> tuple[str, float]:
        from .aws import generate_rds_iam_token

        token = generate_rds_iam_token(
            host=self.host,
            port=self.port,
            username=self.username,
            region=self.region,
            role_arn=self.role_arn,
        )
        return token, time.time() + self.TOKEN_TTL_SECONDS


@dataclass(frozen=True)
class MySQLConnectionArgs:
    """Immutable MySQL connection arguments. Produces the pymysql.connect() kwargs on demand."""

    host: str = ''
    port: int = 0
    user: str = ''
    password: str = field(default='', repr=False)
    unix_socket: str = ''
    defaults_file: str = ''
    # PyMySQL accepts a private key passphrase under `ssl['password']`.
    ssl: dict[str, Any] | None = field(default=None, repr=False)
    ssl_disabled: bool = False
    infer_defaults_file_socket_plaintext: bool = False
    connect_timeout: int = 10
    read_timeout: int | None = None
    charset: str | None = None
    token_provider: TokenProvider | None = None

    def is_ssl_disabled(self) -> bool:
        if self.ssl_disabled:
            return True
        if self.infer_defaults_file_socket_plaintext and self.defaults_file:
            return _defaults_file_selects_plain_socket(self.defaults_file)
        return False

    def as_kwargs(self) -> dict[str, Any]:
        ssl_disabled = self.is_ssl_disabled()
        kwargs: dict[str, Any] = {
            'ssl': None if ssl_disabled else (dict(self.ssl) if self.ssl else None),
            'connect_timeout': self.connect_timeout,
            'read_timeout': self.read_timeout,
            'autocommit': True,
        }
        if ssl_disabled:
            kwargs['ssl_disabled'] = True
        if self.charset:
            kwargs['charset'] = self.charset

        if self.defaults_file != '':
            kwargs['read_default_file'] = self.defaults_file
            return kwargs

        password = self.token_provider.get_token() if self.token_provider else self.password
        kwargs['user'] = self.user
        kwargs['password'] = password

        if self.unix_socket != '':
            kwargs['unix_socket'] = self.unix_socket
        else:
            kwargs['host'] = self.host

        if self.port:
            kwargs['port'] = self.port
        return kwargs


@dataclass
class ManagedConnection:
    lock: threading.RLock = field(default_factory=threading.RLock)
    conn: pymysql.connections.Connection | None = None
    created_at: float = 0.0
    last_used: float = 0.0


class MySQLConnectionManager:
    """
    Single shared authority for MySQL connections.

    pymysql connections are not thread-safe, and each DBMAsyncJob runs on its own thread, so the
    manager vends one persistent, per-key locked connection per consumer key via `get_connection`.
    Short-lived consumers (such as the main check) use `open_connection` to obtain a fresh
    connection that is closed on context exit.
    """

    DEFAULT_PING_INTERVAL = 30.0
    DEFAULT_MAX_LIFETIME = 3600.0

    def __init__(
        self,
        check: Any,
        connection_args: MySQLConnectionArgs,
        *,
        ping_interval: float = DEFAULT_PING_INTERVAL,
        max_lifetime: float = DEFAULT_MAX_LIFETIME,
    ) -> None:
        self._check: Any = check
        self._log = check.log
        self._args = connection_args
        self._ping_interval = ping_interval
        self._max_lifetime = max_lifetime
        # Guards only `_closed` and `_slots` lookup/mutation; network I/O runs outside this lock.
        self._lock = threading.Lock()
        self._slots: dict[str, ManagedConnection] = {}
        self._closed = False

    @contextmanager
    def open_connection(self) -> Iterator[pymysql.connections.Connection]:
        """Open a fresh connection and always close it on context exit."""
        with self._lock:
            if self._closed:
                raise RuntimeError("Connection manager is closed")
        conn = self._create()
        try:
            yield conn
        finally:
            self._close_conn(conn, 'main')

    @contextmanager
    def get_connection(self, key: str) -> Iterator[pymysql.connections.Connection]:
        """Yield a live persistent connection for `key`, creating or rebuilding it as needed."""
        slot = self._get_or_create_slot(key)
        with slot.lock:
            with self._lock:
                if self._closed:
                    raise RuntimeError("Connection manager is closed")

            if slot.conn is not None:
                now = time.monotonic()
                if not getattr(slot.conn, 'open', True):
                    self._close_slot(slot, key)
                elif self._max_lifetime > 0 and (now - slot.created_at) >= self._max_lifetime:
                    self._close_slot(slot, key)
                elif (now - slot.last_used) >= self._ping_interval:
                    if not self._is_alive(slot.conn):
                        self._close_slot(slot, key)

            if slot.conn is None:
                slot.conn = self._create()
                now = time.monotonic()
                slot.created_at = now
                slot.last_used = now

            conn = slot.conn
            try:
                yield conn
            except Exception as exc:
                if is_connection_error(exc, conn):
                    self._close_slot(slot, key)
                raise
            else:
                if getattr(conn, 'open', True):
                    slot.last_used = time.monotonic()
                else:
                    self._close_slot(slot, key)

    def has_connection(self, key: str) -> bool:
        """Return whether an open managed connection is currently cached for `key`."""
        with self._lock:
            slot = self._slots.get(key)
        if slot is None:
            return False
        with slot.lock:
            return slot.conn is not None

    def close(self, key: str) -> None:
        with self._lock:
            slot = self._slots.get(key)
        if slot is None:
            return
        with slot.lock:
            self._close_slot(slot, key)

    def close_all(self) -> None:
        with self._lock:
            self._closed = True
            slots = list(self._slots.items())
            self._slots.clear()
        for key, slot in slots:
            with slot.lock:
                self._close_slot(slot, key)
        # Drop the back-reference to the check so GC can reclaim the check without a cycle.
        self._check = None

    def _get_or_create_slot(self, key: str) -> ManagedConnection:
        with self._lock:
            if self._closed:
                raise RuntimeError("Connection manager is closed")
            slot = self._slots.get(key)
            if slot is None:
                slot = ManagedConnection()
                self._slots[key] = slot
            return slot

    def _is_alive(self, conn: pymysql.connections.Connection) -> bool:
        try:
            conn.ping(reconnect=False)
            return True
        except Exception:
            return False

    def _create(self) -> pymysql.connections.Connection:
        kwargs = self._args.as_kwargs()
        try:
            db = pymysql.connect(**kwargs)
        except pymysql.err.OperationalError as exc:
            # A cached managed-auth token can be rejected before its own expiry, for example when
            # the credentials that signed it expire or are revoked first.
            if exc.args and exc.args[0] == ACCESS_DENIED_ERROR_CODE and self._args.token_provider is not None:
                self._args.token_provider.invalidate()
            if (
                kwargs['ssl'] is None
                and not kwargs.get('ssl_disabled')
                and isinstance(getattr(exc, 'original_exception', None), ssl.SSLError)
            ):
                self._log.warning(
                    "TLS handshake failed (%s). PyMySQL attempts TLS by default when the server advertises SSL "
                    "support. If this server only supports legacy TLS (below TLS 1.2, e.g. MySQL 5.7 with yaSSL), "
                    "set `ssl.mode: disabled` in your check configuration to connect without TLS.",
                    exc.original_exception,
                )
            raise
        try:
            self._apply_session_variables(db)
        except Exception:
            self._close_conn(db, 'new')
            raise
        self._log.debug("Connected to MySQL")
        return db

    def _apply_session_variables(self, db: pymysql.connections.Connection) -> None:
        with closing(db.cursor(CommenterCursor)) as cursor:
            # PyMySQL only sets autocommit if it receives a different value from the server, and there are cases
            # where the server does not report a correct value, so set it explicitly.
            cursor.execute("SET AUTOCOMMIT=1")
            # Lower the lock wait timeout to avoid deadlocks on metadata locks. The server default is a year.
            # https://dev.mysql.com/doc/refman/8.4/en/server-system-variables.html#sysvar_lock_wait_timeout
            cursor.execute("SET LOCK_WAIT_TIMEOUT=5")
            # MySQL 9.5 made version 2 the default JSON format for EXPLAIN, which restructures the plan
            # around access paths (`query_plan`/`inputs`) instead of `query_block`. Pin the format so
            # collected execution plans keep the same shape across server versions. Servers without the
            # variable only ever produce the version 1 format, so there is nothing to pin there.
            # https://dev.mysql.com/doc/refman/9.7/en/explain.html
            version = self._check.version if self._check is not None else None
            if supports_explain_json_format_version(version):
                cursor.execute("SET SESSION explain_json_format_version=1")

    def _close_slot(self, slot: ManagedConnection, key: str) -> None:
        conn = slot.conn
        slot.conn = None
        slot.created_at = 0.0
        slot.last_used = 0.0
        if conn is not None:
            self._close_conn(conn, key)

    def _close_conn(self, conn: pymysql.connections.Connection, key: str) -> None:
        try:
            conn.close()
        except Exception:
            self._log.debug("Failed to close db connection for %s", key, exc_info=True)
