# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
from __future__ import annotations

from dataclasses import dataclass

from datadog_checks.base.log import get_check_logger

VERSION_QUERY = "SELECT pg_catalog.current_setting('server_version_num'), pg_catalog.current_setting('server_version');"


@dataclass(frozen=True, order=True)
class PostgresVersion:
    """PostgreSQL server version decoded from `server_version_num`."""

    major: int
    minor: int = 0
    patch: int = 0

    def __str__(self) -> str:
        return f'{self.major}.{self.minor}.{self.patch}'

    @classmethod
    def from_version_num(cls, version_num: int) -> PostgresVersion:
        """Decode PostgreSQL's `server_version_num` GUC into `(major, minor, patch)`.

        PostgreSQL encodes `server_version_num` as `major * 10000 + minor` for
        versions 10+ and `major * 10000 + minor * 100 + patch` for versions < 10.
        """
        if version_num <= 0:
            raise ValueError(f'Invalid PostgreSQL server_version_num: {version_num}')
        if version_num >= 100000:
            return cls(version_num // 10000, version_num % 10000, 0)
        return cls(version_num // 10000, (version_num // 100) % 100, version_num % 100)


V8_3 = PostgresVersion(8, 3, 0)
V9 = PostgresVersion(9, 0, 0)
V9_1 = PostgresVersion(9, 1, 0)
V9_2 = PostgresVersion(9, 2, 0)
V9_4 = PostgresVersion(9, 4, 0)
V9_6 = PostgresVersion(9, 6, 0)
V10 = PostgresVersion(10, 0, 0)
V11 = PostgresVersion(11, 0, 0)
V12 = PostgresVersion(12, 0, 0)
V13 = PostgresVersion(13, 0, 0)
V14 = PostgresVersion(14, 0, 0)
V15 = PostgresVersion(15, 0, 0)
V16 = PostgresVersion(16, 0, 0)
V17 = PostgresVersion(17, 0, 0)
V18 = PostgresVersion(18, 0, 0)
V19 = PostgresVersion(19, 0, 0)


class VersionUtils:
    def __init__(self):
        self.log = get_check_logger()
        self._is_aurora = None

    @staticmethod
    def get_version_info(db) -> tuple[int, str]:
        """Query `server_version_num` and `server_version` GUCs in one round-trip.

        Querying the GUCs directly avoids stale cached `ParameterStatus` values
        behind connection poolers such as PgBouncer and avoids libpq client-side
        version parsing quirks on 3-/4-part vendor version strings.
        """
        with db as conn:
            with conn.cursor() as cursor:
                cursor.execute(VERSION_QUERY)
                row = cursor.fetchone()
                if not row or row[0] is None or row[1] is None:
                    raise ValueError(
                        'Unable to determine Postgres version: server_version_num query returned no rows or NULL values'
                    )
                version_num, raw_version = row
                return int(version_num), raw_version

    def is_aurora(self, db):
        if self._is_aurora is not None:
            return self._is_aurora
        with db as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM pg_available_extension_versions "
                    "WHERE name ILIKE '%aurora%' OR comment ILIKE '%aurora%' "
                    "LIMIT 1;"
                )
                if cursor.fetchone():
                    # This query will pollute PG logs in non aurora versions,
                    # but is the only reliable way to detect aurora.
                    # Since we found aurora extensions, this should exist.
                    try:
                        cursor.execute('select AURORA_VERSION();')
                        self._is_aurora = True
                        return self._is_aurora
                    except Exception as e:
                        self.log.debug(
                            "Captured exception %s while determining if the DB is aurora. Assuming is not", str(e)
                        )
                self._is_aurora = False
                return self._is_aurora
