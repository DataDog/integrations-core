# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import xml.etree.ElementTree as ET
from time import time

from datadog_checks.base import is_affirmative
from datadog_checks.base.utils.db.sql import compute_sql_signature
from datadog_checks.base.utils.db.utils import DBMAsyncJob, default_json_event_encoding, obfuscate_sql_with_metadata
from datadog_checks.base.utils.serialization import json
from datadog_checks.base.utils.tracking import tracked_method
from datadog_checks.sqlserver.config import SQLServerConfig
from datadog_checks.sqlserver.const import STATIC_INFO_ENGINE_EDITION, STATIC_INFO_VERSION
from datadog_checks.sqlserver.database_metrics.xe_session_metrics import XE_EVENT_FILE, XE_RING_BUFFER
from datadog_checks.sqlserver.queries import (
    DEADLOCK_TIMESTAMP_ALIAS,
    DEADLOCK_XML_ALIAS,
    DEFAULT_DM_XE_SESSIONS,
    DEFAULT_DM_XE_TARGETS,
    XE_SESSION_DATADOG,
    XE_SESSION_SYSTEM,
    get_deadlocks_query,
    get_xe_sessions_query,
)
from datadog_checks.sqlserver.utils import is_azure_sql_database, raise_if_cancelled

DEFAULT_COLLECTION_INTERVAL = 600
MAX_DEADLOCKS = 100
MAX_PAYLOAD_BYTES = 19_000_000

PAYLOAD_TIMESTAMP = "deadlock_timestamp"
PAYLOAD_QUERY_SIGNATURE = "query_signatures"
PAYLOAD_XML = "xml"

NO_XE_SESSION_ERROR = f"No XE session `{XE_SESSION_DATADOG}` found"
OBFUSCATION_ERROR = "ERROR: failed to obfuscate"


def agent_check_getter(self):
    return self._check


class Deadlocks(DBMAsyncJob):
    def __init__(self, check, config: SQLServerConfig):
        self._check = check
        self._log = self._check.log
        self._config = config
        self._last_deadlock_timestamp = time()
        self._max_deadlocks = config.deadlocks_config.get("max_deadlocks", MAX_DEADLOCKS)
        self._deadlock_payload_max_bytes = MAX_PAYLOAD_BYTES
        self.collection_interval = config.deadlocks_config.get("collection_interval", DEFAULT_COLLECTION_INTERVAL)
        self._force_convert_xml_to_str = False
        self._xe_session_name = None
        self._xe_session_target = None
        self._dm_xe_targets = DEFAULT_DM_XE_TARGETS
        self._dm_xe_sessions = DEFAULT_DM_XE_SESSIONS
        self._is_azure_sql_database = False
        super(Deadlocks, self).__init__(
            check,
            run_sync=is_affirmative(self._config.deadlocks_config.get('run_sync', False)),
            enabled=self._config.deadlocks_config.get('enabled', False),
            expected_db_exceptions=(),
            min_collection_interval=self._config.min_collection_interval,
            dbms=check.dbms,
            rate_limit=1 / float(self.collection_interval),
            job_name="deadlocks",
            shutdown_callback=self._close_db_conn,
        )
        self._conn_key_prefix = "dbm-deadlocks-"

    def shutdown(self) -> None:
        self._check = None

    def _close_db_conn(self):
        pass

    def obfuscate_no_except_wrapper(self, sql_text):
        try:
            sql_text = obfuscate_sql_with_metadata(
                sql_text, self._config.obfuscator_options, replace_null_character=True
            )['query']
        except Exception as e:
            sql_text = OBFUSCATION_ERROR
            error_text = "Failed to obfuscate sql text within a deadlock"
            if self._config.log_unobfuscated_queries:
                error_text += "=[%s]" % sql_text
            error_text += " | err=[%s]"
            self._log.error(error_text, e)
        return sql_text

    def _obfuscate_xml(self, root):
        process_list = root.find(".//process-list")
        if process_list is None:
            raise Exception("process-list element not found. The deadlock XML is in an unexpected format.")
        query_signatures = []
        seen_spids = set()
        for process in process_list.findall('process'):
            skip_signature = False
            spid = process.get('spid')
            if spid is not None:
                try:
                    spid = int(spid)
                except ValueError:
                    self._log.error("spid not an integer. Skipping query signature computation.")
                    skip_signature = True
                else:
                    # Parallel queries report several processes with the same spid.
                    skip_signature = spid in seen_spids
                    seen_spids.add(spid)
            else:
                self._log.error("spid not found in process element. Skipping query signature computation.")
                skip_signature = True

            # Setting `signature` for the first function on the stack
            signature = None
            for frame in process.findall('.//frame'):
                if frame.text is not None and frame.text != "unknown":
                    is_unknown = frame.text.strip() == "unknown"
                    frame.text = self.obfuscate_no_except_wrapper(frame.text)
                    if signature is None and not is_unknown and frame.text != OBFUSCATION_ERROR:
                        signature = compute_sql_signature(frame.text)

            for inputbuf in process.findall('.//inputbuf'):
                if inputbuf.text is not None:
                    inputbuf.text = self.obfuscate_no_except_wrapper(inputbuf.text)
                    if signature is None and inputbuf.text != OBFUSCATION_ERROR:
                        signature = compute_sql_signature(inputbuf.text)

            if not skip_signature:
                query_signatures.append({"spid": spid, "signature": signature})

        return query_signatures

    def _get_lookback_seconds(self):
        return min(-60, self._last_deadlock_timestamp - time())

    def _get_connector(self):
        return self._check.connection.connector

    def _set_xe_session_name(self):
        with self._check.connection.open_managed_default_connection(self._conn_key_prefix):
            with self._check.connection.get_managed_cursor(self._conn_key_prefix) as cursor:
                if self._xe_session_name is None:
                    cursor.execute(
                        get_xe_sessions_query(dm_xe_targets=self._dm_xe_targets, dm_xe_sessions=self._dm_xe_sessions)
                    )
                    rows = cursor.fetchall()
                    if not rows:
                        raise NoXESessionError(NO_XE_SESSION_ERROR)
                    xe_system_found = False
                    xe_system_xe_file_found = False
                    for row in rows:
                        (session, target) = row
                        if session in (XE_SESSION_DATADOG):
                            self._xe_session_name = session
                            self._xe_session_target = target
                            return
                        if session == XE_SESSION_SYSTEM:
                            xe_system_found = True
                            if target == XE_EVENT_FILE:
                                xe_system_xe_file_found = True

                    if xe_system_found:
                        self._xe_session_name = XE_SESSION_SYSTEM
                        if xe_system_xe_file_found:
                            self._xe_session_target = XE_EVENT_FILE
                        else:
                            self._xe_session_target = XE_RING_BUFFER
                        return
        raise NoXESessionError(NO_XE_SESSION_ERROR)

    def _query_deadlocks(self) -> list[dict] | None:
        """The deadlocks since the last collection, or None when no XE session to read them from was found."""
        raise_if_cancelled(self._cancel_event)

        if self._xe_session_name is None:
            engine_edition = self._check.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, "")
            if is_azure_sql_database(engine_edition):
                self._is_azure_sql_database = True
                self._dm_xe_targets = "sys.dm_xe_database_session_targets"
                self._dm_xe_sessions = "sys.dm_xe_database_sessions"
            try:
                self._set_xe_session_name()
            except NoXESessionError as e:
                self._log.error(str(e))
                return None
            self._log.info(
                f'Using XE session [{self._xe_session_name}], target [{self._xe_session_target}] to collect deadlocks'
            )

        with self._check.connection.open_managed_default_connection(self._conn_key_prefix):
            with self._check.connection.get_managed_cursor(self._conn_key_prefix) as cursor:
                convert_xml_to_str = False
                if self._force_convert_xml_to_str or self._get_connector() == "adodbapi":
                    convert_xml_to_str = True
                level = ""
                if self._is_azure_sql_database:
                    level = "database_"
                query = get_deadlocks_query(
                    convert_xml_to_str=convert_xml_to_str,
                    xe_session_name=self._xe_session_name,
                    xe_target_name=self._xe_session_target,
                    dm_xe_targets=self._dm_xe_targets,
                    dm_xe_sessions=self._dm_xe_sessions,
                    level=level,
                )
                lookback = self._get_lookback_seconds()
                self._log.debug(
                    "Running query %s with max deadlocks %s and lookback %s",
                    query,
                    self._max_deadlocks,
                    lookback,
                )
                try:
                    cursor.execute(query, (self._max_deadlocks, lookback))
                except Exception as e:
                    if "Data column of Unknown ADO type" in str(e):
                        raise Exception(f"{str(e)} | cursor.description: {cursor.description} | query: {query}")
                    raise e

                columns = [column[0] for column in cursor.description]
                return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def _create_deadlock_rows(self):
        db_rows = self._query_deadlocks()
        if db_rows is None:
            # Nothing was read, so the timestamp stays and the next read gets the deadlocks since it.
            return []
        deadlock_events = []
        for row in db_rows:
            try:
                root = ET.fromstring(row[DEADLOCK_XML_ALIAS])
            except Exception as e:
                self._log.error(
                    """An error occurred while collecting SQLServer deadlocks.
                        One of the deadlock XMLs couldn't be parsed. The error: {}. XML: {}""".format(e, row)
                )
                continue
            query_signatures = {}
            try:
                query_signatures = self._obfuscate_xml(root)
            except Exception as e:
                error = "An error occurred while obfuscating SQLServer deadlocks. The error: {}".format(e)
                self._log.error(error)
                continue

            deadlock_events.append(
                {
                    PAYLOAD_TIMESTAMP: row[DEADLOCK_TIMESTAMP_ALIAS],
                    PAYLOAD_XML: ET.tostring(root, encoding='unicode'),
                    PAYLOAD_QUERY_SIGNATURE: query_signatures,
                }
            )
        self._last_deadlock_timestamp = time()
        return deadlock_events

    @tracked_method(agent_check_getter=agent_check_getter)
    def collect_deadlocks(self):
        rows = self._create_deadlock_rows()
        if not rows:
            return
        # The same envelope is measured and sent, so its size can't change between the two.
        event = self._create_deadlock_event([])
        for batch in self._split_deadlock_rows(rows, len(_serialize(event))):
            payload = _serialize({**event, "sqlserver_deadlocks": batch})
            self._log.debug("Deadlocks payload: %s", str(payload))
            self._check.database_monitoring_query_activity(payload)

    def _split_deadlock_rows(self, rows: list[dict], envelope_bytes: int) -> list[list[dict]]:
        """Split the deadlock rows into batches whose serialized payloads fit in the max payload size.

        `envelope_bytes` is the size of the serialized event with no deadlocks. A deadlock too large to fit
        in a payload on its own is dropped.
        """
        max_bytes = self._deadlock_payload_max_bytes
        # The JSON implementations separate list items with "," or ", ".
        separator_bytes = len(_serialize([0, 0])) - len(_serialize([0])) - 1
        batches = []
        batch = []
        batch_bytes = envelope_bytes
        for row in rows:
            row_bytes = len(_serialize(row))
            if envelope_bytes + row_bytes > max_bytes:
                self._log.warning(
                    "Dropped the deadlock from %s: its payload of %s bytes exceeds the max of %s bytes",
                    row[PAYLOAD_TIMESTAMP],
                    envelope_bytes + row_bytes,
                    max_bytes,
                )
                continue
            if batch and batch_bytes + separator_bytes + row_bytes > max_bytes:
                batches.append(batch)
                batch = []
                batch_bytes = envelope_bytes
            if batch:
                batch_bytes += separator_bytes
            batch.append(row)
            batch_bytes += row_bytes
        if batch:
            batches.append(batch)
        return batches

    def _create_deadlock_event(self, deadlock_rows):
        event = {
            "host": self._check.reported_hostname,
            "database_instance": self._check.database_identifier,
            "ddagentversion": self._check.agent_version,
            "ddsource": "sqlserver",
            "dbm_type": "deadlocks",
            "collection_interval": self.collection_interval,
            "ddtags": self._check.tag_manager.get_tags(),
            "timestamp": time() * 1000,
            'sqlserver_version': self._check.static_info_cache.get(STATIC_INFO_VERSION, ""),
            'sqlserver_engine_edition': self._check.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, ""),
            "cloud_metadata": self._check.cloud_metadata,
            'service': self._config.service,
            "sqlserver_deadlocks": deadlock_rows,
        }
        return event

    def run_job(self):
        self.collect_deadlocks()


def _serialize(data: dict | list) -> str | bytes:
    """Serialize a payload as sent, so its length is its size in bytes: the JSON is either bytes or ASCII."""
    return json.dumps(data, default=default_json_event_encoding)


class NoXESessionError(Exception):
    pass
