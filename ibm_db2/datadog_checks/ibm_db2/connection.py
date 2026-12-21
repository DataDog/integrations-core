# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from re import compile
from typing import TYPE_CHECKING, Any, Callable, Iterator

import ibm_db

from datadog_checks.base.utils.db.sql_commenter import add_sql_comment

if TYPE_CHECKING:
    from .config_models import InstanceConfig
    from .ibm_db2 import IbmDb2Check


SQLCODE_PATTERN = compile(r'\bSQLCODE\s*=\s*(-?\d+)')
SQLSTATE_PATTERN = compile(r'\bSQLSTATE\s*=\s*([0-9A-Z]{5})')
DDIGNORE_COMMENT = '/* DDIGNORE */'


def get_sql_diagnostics(error: Exception | None) -> tuple[int | None, str | None]:
    message = str(error) if error is not None else ''
    code = SQLCODE_PATTERN.search(message)
    state = SQLSTATE_PATTERN.search(message)
    return int(code[1]) if code else None, state[1] if state else None


class Db2ConnectionError(Exception):
    """Exception raised when a Db2 connection cannot be established."""


def get_connection_data(
    db: str,
    username: str,
    password: str,
    host: str | None,
    port: int | None,
    security: str | None,
    tls_cert: str | None,
    connection_timeout: int | None,
) -> tuple[str, str, str]:
    if host:
        target = 'database={};hostname={};port={};protocol=tcpip;uid={};pwd={}'.format(
            db, host, port, username, password
        )
        username = ''
        password = ''
        if security == 'ssl':
            target = '{};security=ssl;'.format(target)
        if tls_cert:
            target = '{};security=ssl;sslservercertificate={}'.format(target, tls_cert)
        if connection_timeout:
            target = '{};connecttimeout={}'.format(target, connection_timeout)
    else:  # no cov
        target = db

    return target, username, password


class Db2Connection:
    def __init__(
        self,
        check: IbmDb2Check,
        config: InstanceConfig,
        on_reconnect: Callable[[], None] | None = None,
        *,
        autocommit: bool = True,
        query_timeout: int | None = None,
    ):
        self._check = check
        self._config = config
        self._on_reconnect = on_reconnect
        self._autocommit = autocommit
        self._query_timeout = query_timeout
        self.conn = None

    def connect(self) -> None:
        """Open a new connection, leaving `conn` as `None` if it fails."""
        target, username, password = get_connection_data(
            self._config.db,
            self._config.username,
            self._config.password,
            self._config.host,
            self._config.port,
            self._config.security,
            self._config.tls_cert,
            self._config.connection_timeout,
        )

        # Get column names in lower case
        connection_options = {ibm_db.ATTR_CASE: ibm_db.CASE_LOWER}
        if not self._autocommit:
            connection_options[ibm_db.SQL_ATTR_AUTOCOMMIT] = ibm_db.SQL_AUTOCOMMIT_OFF
        if self._query_timeout is not None:
            # callproc prepares and executes internally. Set its timeout before it allocates the statement.
            target = (
                f'{target.rstrip(";")};QueryTimeout={self._query_timeout};'
                if self._config.host
                else (f'dsn={target};uid={username};pwd={password};QueryTimeout={self._query_timeout};')
            )
            username = password = ''

        mode = 'hosted' if self._config.host else 'cataloged'
        self._check.log.debug('Attempting to connect to Db2 (%s)', mode)
        try:
            self.conn = ibm_db.connect(target, username, password, connection_options)
        except Exception as error:
            code, state = get_sql_diagnostics(error)
            # The target and driver message can both contain credentials.
            self._check.log.error('Unable to connect to Db2 (%s): SQLCODE=%s SQLSTATE=%s', mode, code, state)
            self.conn = None

    def ensure_connected(self) -> Any:
        """Return an active driver connection, or raise `Db2ConnectionError` if connecting fails."""
        if self.conn is not None and ibm_db.active(self.conn):
            return self.conn

        self.close()
        self.connect()
        if self.conn is None:
            raise Db2ConnectionError("Unable to create new connection")
        if self._on_reconnect is not None:
            self._on_reconnect()
        return self.conn

    def iter_rows(
        self,
        query: str,
        method: Callable[[Any], Any],
        *,
        ignore_query_metric: bool = False,
        retry_on_error: bool = True,
    ) -> Iterator[Any]:
        """
        Execute `query` and yield rows fetched with `method` (an `ibm_db` fetch function).

        Set `ignore_query_metric` for check-owned SQL to keep it out of DBM query collection.
        By default, if execution fails, reconnects once, calls `on_reconnect`, and retries. Raises
        `Db2ConnectionError` if the reconnect fails.
        """
        query = add_sql_comment(query, service='datadog-agent')
        if ignore_query_metric:
            query = f'{DDIGNORE_COMMENT} {query}'
        # https://github.com/ibmdb/python-ibmdb/wiki/APIs
        try:
            cursor = ibm_db.exec_immediate(self.conn, query)
        except Exception as e:
            if not retry_on_error:
                raise
            error = str(e)
            self._check.log.error("Error executing query: %s.\nAttempting to reconnect", error)
            # ToDo: Probably the best strategy here would be to just set self.conn = None, abort the current check run
            # and retry on the next check run.
            self.connect()
            if self._on_reconnect is not None:
                self._on_reconnect()
            if self.conn is None:
                raise Db2ConnectionError("Unable to create new connection")

            cursor = ibm_db.exec_immediate(self.conn, query)

        row = method(cursor)
        while row is not False:
            yield row

            # Get next row, if any
            row = method(cursor)

    def close(self) -> None:
        if self.conn is None:
            return
        try:
            ibm_db.close(self.conn)
        except Exception as error:
            code, state = get_sql_diagnostics(error)
            self._check.log.debug('Error closing Db2 connection: SQLCODE=%s SQLSTATE=%s', code, state)
        self.conn = None
