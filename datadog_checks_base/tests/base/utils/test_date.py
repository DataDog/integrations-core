# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from datetime import datetime, timedelta, timezone

import pytest

from datadog_checks.base.utils.date import parse_rfc3339


def tz(minutes: int) -> timezone:
    return timezone(timedelta(minutes=minutes))


@pytest.mark.parametrize(
    'timestamp, expected',
    [
        pytest.param('2019-02-18T16:00:06Z', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(0)), id='utc-z'),
        pytest.param('2019-02-18t16:00:06z', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(0)), id='lowercase'),
        pytest.param('2019-02-18 16:00:06Z', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(0)), id='space-separator'),
        pytest.param('2019-02-18T16:00:06', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(0)), id='no-offset-is-utc'),
        pytest.param(
            '2019-02-18T16:00:06+05:30', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(330)), id='positive-offset'
        ),
        pytest.param(
            '2019-02-18T16:00:06-04:30', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(-270)), id='negative-offset'
        ),
        pytest.param('2019-02-18T16:00:06+5:30', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(330)), id='one-digit-hour'),
        pytest.param(
            '2019-02-18T16:00:06-00:30', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(-30)), id='negative-zero-hour-offset'
        ),
        pytest.param('2019-02-18T16:00:06 ', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(0)), id='trailing-space-is-utc'),
    ],
)
def test_parse_rfc3339_without_fraction(timestamp: str, expected: datetime):
    assert parse_rfc3339(timestamp) == expected


@pytest.mark.parametrize(
    'fraction, microsecond',
    [
        pytest.param('.0', 0, id='zero'),
        pytest.param('.1', 100000, id='one-digit'),
        pytest.param('.123', 123000, id='milliseconds'),
        pytest.param('.001', 1000, id='leading-zeros'),
        pytest.param('.123456', 123456, id='microseconds'),
        pytest.param('.000001', 1, id='one-microsecond'),
        pytest.param('.000249', 249, id='float-precision'),
        pytest.param('.123456789', 123456, id='nanoseconds-truncated'),
        pytest.param('.9999999', 999999, id='truncated-not-rounded-up'),
        pytest.param('.999999999', 999999, id='nanoseconds-near-one'),
        pytest.param('.000000001', 0, id='sub-microsecond-truncated'),
        pytest.param(',123', 123000, id='comma-separator'),
    ],
)
def test_parse_rfc3339_fractional_seconds(fraction: str, microsecond: int):
    assert parse_rfc3339(f'2019-02-18T16:00:06{fraction}Z') == datetime(
        2019, 2, 18, 16, 0, 6, microsecond, tzinfo=tz(0)
    )


def test_parse_rfc3339_fraction_with_offset():
    assert parse_rfc3339('2019-02-18T16:00:06.5-04:30') == datetime(2019, 2, 18, 16, 0, 6, 500000, tzinfo=tz(-270))


@pytest.mark.parametrize(
    'offset, name',
    [
        pytest.param('Z', 'UTC', id='utc'),
        pytest.param('+05:00', 'UTC+05:00', id='whole-hour'),
        pytest.param('+05:30', 'UTC+05:30', id='positive'),
        pytest.param('-04:30', 'UTC-04:30', id='negative'),
        pytest.param('-00:30', 'UTC-00:30', id='negative-zero-hour'),
    ],
)
def test_parse_rfc3339_tzname(offset: str, name: str):
    assert parse_rfc3339(f'2019-02-18T16:00:06{offset}').tzname() == name


def test_parse_rfc3339_naive_datetime_gets_utc():
    assert parse_rfc3339(datetime(2019, 2, 18, 16, 0, 6)).utcoffset() == timedelta(0)


def test_parse_rfc3339_aware_datetime_is_unchanged():
    value = datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(330))
    assert parse_rfc3339(value) is value
