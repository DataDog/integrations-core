# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
import mock
import pytest

from datadog_checks.postgres.util import payload_pg_version
from datadog_checks.postgres.version_utils import (
    V9_6,
    V10,
    V11,
    V12,
    V18,
    V19,
    VERSION_QUERY,
    PostgresVersion,
    VersionUtils,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    'version_num, expected, expected_payload',
    [
        pytest.param(80323, PostgresVersion(8, 3, 23), 'v8.3.23', id='pg8_3'),
        pytest.param(90624, PostgresVersion(9, 6, 24), 'v9.6.24', id='pg9_6'),
        pytest.param(100000, PostgresVersion(10, 0, 0), 'v10.0.0', id='pg10_0'),
        pytest.param(110022, PostgresVersion(11, 22, 0), 'v11.22.0', id='pg11_22'),
        pytest.param(140105, PostgresVersion(14, 105, 0), 'v14.105.0', id='pg14_3digit_minor'),
        pytest.param(160002, PostgresVersion(16, 2, 0), 'v16.2.0', id='pg16_2'),
        pytest.param(190000, PostgresVersion(19, 0, 0), 'v19.0.0', id='pg19_0'),
    ],
)
def test_from_version_num(version_num, expected, expected_payload):
    version = PostgresVersion.from_version_num(version_num)

    assert version == expected
    assert payload_pg_version(version) == expected_payload


@pytest.mark.parametrize('invalid_num', [0, -1])
def test_from_version_num_rejects_non_positive(invalid_num):
    with pytest.raises(ValueError):
        PostgresVersion.from_version_num(invalid_num)


def test_version_ordering():
    pg9_5 = PostgresVersion.from_version_num(90525)
    pg11_22 = PostgresVersion.from_version_num(110022)
    pg18_0 = PostgresVersion.from_version_num(180000)
    pg19_0 = PostgresVersion.from_version_num(190000)

    assert pg9_5 < V9_6 < V10 < V11 < pg11_22 < V12 < V18 <= pg18_0 < V19 <= pg19_0


def test_get_version_info_queries_gucs():
    cursor = mock.MagicMock()
    cursor.fetchone.return_value = ('160002', '16.2 (Debian 16.2-1.pgdg120+2)')
    db = mock.MagicMock()
    db.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor

    version_num, raw_version = VersionUtils.get_version_info(db)

    cursor.execute.assert_called_once_with(VERSION_QUERY)
    assert version_num == 160002
    assert raw_version == '16.2 (Debian 16.2-1.pgdg120+2)'


@pytest.mark.parametrize('row', [None, (None, '16.2'), (160002, None)])
def test_get_version_info_raises_on_incomplete_result(row):
    cursor = mock.MagicMock()
    cursor.fetchone.return_value = row
    db = mock.MagicMock()
    db.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor

    with pytest.raises(ValueError, match='server_version_num'):
        VersionUtils.get_version_info(db)
