# Copyright 2017 The Kubernetes Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# The legacy parser and `TimezoneInfo` were copied from the kubernetes-client/python-base repository as a
# workaround for https://github.com/kubernetes-client/python/issues/771
#
# Original URL:
# https://github.com/kubernetes-client/python-base/blob/824c03c7eee71dd5ac52fada8d7d36aecf81a781/config/dateutil.py

import math
import re
import warnings
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

DEPRECATION_MESSAGE = '{} is deprecated and will be removed in the next major version of datadog-checks-base. {}'


class LegacyTimezoneInfo(tzinfo):
    def __init__(self, h: int, m: int):
        # The minutes take the sign of the hours, unless the hours are 0 (as in -00:30).
        self._delta = timedelta(hours=h, minutes=math.copysign(m, h) if h else m)
        self._name = timezone(self._delta).tzname(None)

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return self._delta

    def tzname(self, dt: datetime | None) -> str:
        return self._name

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)


DEPRECATED_NAMES = {
    'TimezoneInfo': (LegacyTimezoneInfo, 'Use `datetime.timezone` instead.'),
    'UTC': (timezone.utc, 'Use `datetime.timezone.utc` instead.'),
}


def __getattr__(name: str) -> Any:
    if name in DEPRECATED_NAMES:
        value, replacement = DEPRECATED_NAMES[name]
        # `DeprecationWarning` is hidden by default outside `__main__`, so it would never reach the Agent log.
        warnings.warn(
            DEPRECATION_MESSAGE.format(f'`datadog_checks.base.utils.date.{name}`', replacement),
            FutureWarning,
            stacklevel=2,
        )
        return value
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


# ref https://www.ietf.org/rfc/rfc3339.txt
_re_rfc3339 = re.compile(
    r"(\d\d\d\d)-(\d\d)-(\d\d)"  # full-date
    r"[ Tt]"  # Separator
    r"(\d\d):(\d\d):(\d\d)([.,]\d+)?"  # partial-time
    r"([zZ ]|[-+]\d\d?:\d\d)?",  # time-offset
    re.VERBOSE + re.IGNORECASE,
)
_re_timezone = re.compile(r"([-+])(\d\d?):?(\d\d)?")


def _legacy_parse_rfc3339(s: str) -> datetime:
    """
    Parse the timestamps the regular expression accepts anywhere in `s`, including some that are not valid RFC 3339.
    """
    match = _re_rfc3339.search(s)
    # Without a captured offset, a sign right after the match starts one the regular expression cannot read, so it
    # must not default to UTC.
    if match is None or (match.group(8) in (None, ' ') and s[match.end() : match.end() + 1] in ('+', '-')):
        raise ValueError(
            f'Invalid RFC 3339 timestamp: {s!r}. `parse_rfc3339` only parses RFC 3339 timestamps, '
            'whose offset is `Z` or `+HH:MM`/`-HH:MM`.'
        )
    groups = match.groups()
    microsecond = 0
    if groups[6] is not None:
        # Truncate on the digit string: float() loses precision and rounding can reach 1000000.
        microsecond = int(groups[6][1:7].ljust(6, '0'))
    tz = timezone.utc
    if groups[7] is not None and groups[7] not in ('Z', 'z', ' '):
        sign, hours, minutes = _re_timezone.search(groups[7]).groups()
        offset = timedelta(hours=int(hours), minutes=int(minutes or 0))
        tz = timezone(-offset if sign == '-' else offset)
    return datetime(*(int(group) for group in groups[:6]), microsecond, tzinfo=tz)


def parse_rfc3339(s: str | datetime) -> datetime:
    """
    Parse an RFC 3339 timestamp into an aware `datetime`. A timestamp without an offset is in UTC.
    """
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=timezone.utc)
    try:
        # RFC 3339 allows a lowercase `t` and `z`, which `fromisoformat` rejects.
        parsed = datetime.fromisoformat(s.upper())
    except ValueError:
        parsed = _legacy_parse_rfc3339(s)
        warnings.warn(
            DEPRECATION_MESSAGE.format(
                'Parsing timestamps that are not valid RFC 3339 with `parse_rfc3339`',
                'Pass a valid RFC 3339 timestamp instead.',
            ),
            FutureWarning,
            stacklevel=2,
        )
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def format_rfc3339(date_time: datetime) -> str:
    if date_time.tzinfo is None:
        date_time = date_time.replace(tzinfo=timezone.utc)
    return date_time.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
