# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from datetime import datetime, timedelta, timezone

import pytest

from datadog_checks.base.__about__ import __version__
from datadog_checks.base.utils import date
from datadog_checks.base.utils.date import format_rfc3339, parse_rfc3339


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
        pytest.param(
            '2019-02-18T16:00:06-00:30', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(-30)), id='negative-zero-hour-offset'
        ),
        pytest.param(
            '2019-02-18T16:00:06+05', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(300)), id='offset-without-minutes'
        ),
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


def test_parse_rfc3339_naive_datetime_gets_utc():
    assert parse_rfc3339(datetime(2019, 2, 18, 16, 0, 6)).utcoffset() == timedelta(0)


def test_parse_rfc3339_aware_datetime_is_unchanged():
    value = datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(330))
    assert parse_rfc3339(value) is value


@pytest.mark.parametrize(
    'offset, name',
    [
        pytest.param('Z', 'UTC', id='utc'),
        pytest.param('+05:00', 'UTC+05:00', id='whole-hour'),
        pytest.param('-04:30', 'UTC-04:30', id='negative'),
        pytest.param('-00:30', 'UTC-00:30', id='negative-zero-hour'),
    ],
)
def test_parse_rfc3339_tzname(offset: str, name: str):
    assert parse_rfc3339(f'2019-02-18T16:00:06{offset}').tzname() == name


@pytest.mark.parametrize(
    'timestamp, expected',
    [
        pytest.param('2019-02-18T16:00:06+5:30', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(330)), id='one-digit-hour'),
        pytest.param(
            '2019-02-18T16:00:06-0:30', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(-30)), id='one-digit-zero-hour'
        ),
        pytest.param('2019-02-18T16:00:06 ', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(0)), id='trailing-space'),
        pytest.param(
            'finished at 2019-02-18T16:00:06Z', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(0)), id='surrounding-text'
        ),
        pytest.param(
            '2019-02-18T16:00:06+5', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(300)), id='one-digit-hour-only'
        ),
        pytest.param(
            '2019-02-18T16:00:06+05 ', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(300)), id='hour-only-trailing-space'
        ),
        pytest.param(
            '2019-02-18T16:00:06+0530 ', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(330)), id='no-colon-trailing-space'
        ),
        pytest.param(
            '2019-02-18T16:00:06+130 ', datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(90)), id='three-digit-trailing-space'
        ),
        pytest.param(
            'finished at 2019-02-18T16:00:06+05',
            datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(300)),
            id='hour-only-surrounding-text',
        ),
    ],
)
def test_parse_rfc3339_invalid_timestamp_falls_back_with_warning(timestamp: str, expected: datetime):
    with pytest.warns(FutureWarning, match='not valid RFC 3339'):
        assert parse_rfc3339(timestamp) == expected


def test_parse_rfc3339_unparseable_timestamp_raises():
    with pytest.raises(ValueError, match='Invalid RFC 3339 timestamp'):
        parse_rfc3339('not a timestamp')


@pytest.mark.parametrize(
    'value, expected',
    [
        pytest.param(datetime(2019, 2, 18, 16, 0, 6), '2019-02-18T16:00:06Z', id='naive-is-utc'),
        pytest.param(datetime(2019, 2, 18, 16, 0, 6, tzinfo=tz(120)), '2019-02-18T14:00:06Z', id='converted-to-utc'),
    ],
)
def test_format_rfc3339(value: datetime, expected: str):
    assert format_rfc3339(value) == expected


def test_deprecated_utc_is_the_tzinfo_of_parsed_utc_timestamps():
    with pytest.warns(FutureWarning, match='date.UTC'):
        utc = date.UTC
    assert parse_rfc3339('2019-02-18T16:00:06Z').tzinfo is utc


@pytest.mark.parametrize(
    'hours, minutes, offset, name',
    [
        pytest.param(5, 30, 330, 'UTC+05:30', id='positive'),
        pytest.param(5, 0, 300, 'UTC+05:00', id='whole-hour'),
        pytest.param(-4, 30, -270, 'UTC-04:30', id='negative'),
        pytest.param(0, -30, -30, 'UTC-00:30', id='negative-zero-hour'),
    ],
)
def test_deprecated_timezone_info(hours: int, minutes: int, offset: int, name: str):
    with pytest.warns(FutureWarning, match='date.TimezoneInfo'):
        timezone_info = date.TimezoneInfo(hours, minutes)
    assert (timezone_info.utcoffset(None), timezone_info.tzname(None)) == (timedelta(minutes=offset), name)


def test_deprecations_are_removed_in_the_next_major():
    assert int(__version__.split('.')[0]) < 40, (
        'This test exists so that datadog-checks-base 40.0.0 is not released with the deprecations it promised to '
        'remove from `utils/date.py`: the `parse_rfc3339` fallback for timestamps that are not valid RFC 3339, `UTC` '
        'and `TimezoneInfo`. Do not remove them in the release PR. Before releasing, merge a separate PR that removes '
        'them, adds a `.removed` changelog entry so users see the removal, and deletes this test.'
    )
