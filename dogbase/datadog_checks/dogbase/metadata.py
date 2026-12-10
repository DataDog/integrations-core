# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from typing import TYPE_CHECKING

from clickhouse_connect.driver.exceptions import DatabaseError

if TYPE_CHECKING:
    from datadog_checks.dogbase import DogbaseCheck

from datadog_checks.base.utils.db.utils import DBMAsyncJob
from datadog_checks.base.utils.tracking import tracked_method

from .schemas import DogbaseSchemaCollector
from .utils import is_missing_table_error


def agent_check_getter(self):
    return self._check


class DogbaseMetadata(DBMAsyncJob):
    """Top-level DBM job that drives the schema collector on its configured cadence."""

    def __init__(self, check: DogbaseCheck):
        collection_interval = check._config.collect_schemas.collection_interval
        super(DogbaseMetadata, self).__init__(
            check,
            rate_limit=1 / collection_interval,
            run_sync=check._config.collect_schemas.run_sync,
            enabled=check._config.collect_schemas.enabled,
            dbms=check.dbms,
            min_collection_interval=check._config.min_collection_interval,
            expected_db_exceptions=(DatabaseError,),
            job_name='dogbase-metadata',
        )
        self._check = check
        self._collection_interval = collection_interval
        self._schema_collector = DogbaseSchemaCollector(check)
        self._schema_collector._cancel_event = self._cancel_event

    def shutdown(self) -> None:
        if self._schema_collector is not None:
            self._schema_collector.close()
        # The collector holds the check too, so dropping it here releases both.
        self._schema_collector = None
        self._check = None

    @tracked_method(agent_check_getter=agent_check_getter)
    def run_job(self):
        if not self._check.has_system_table('tables') or not self._check.has_system_table('columns'):
            self._log.info("system.tables or system.columns not present on this Dogbase instance; skipping schemas.")
            return
        try:
            self._schema_collector.collect_schemas()
        except Exception as e:
            if is_missing_table_error(e):
                self._log.info("Schema catalog tables not present on this Dogbase instance: %s", e)
                return
            self._log.exception("Schema collection failed")
