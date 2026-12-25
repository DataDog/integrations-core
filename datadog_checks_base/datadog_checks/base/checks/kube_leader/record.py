# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
from datetime import datetime, timezone
from typing import Any


class ElectionRecord(object):
    def __init__(self):
        super(ElectionRecord, self).__init__()

    @property
    def seconds_until_renew(self):
        """
        Returns the number of seconds between the current time
        and the set renew time. It can be negative if the
        leader election is running late.
        """
        delta = self.renew_time - datetime.now(self.renew_time.tzinfo)
        return delta.total_seconds()

    @property
    def summary(self):
        return "Leader: {} since {}, next renew {}".format(self.leader_name, self.acquire_time, self.renew_time)


def _parse_timestamp(value: str | None) -> datetime | None:
    """Return `None` for missing or invalid timestamps and treat a missing offset as UTC.

    Preserve the SDK's date-time separators and require hours, minutes, and seconds. `fromisoformat`
    also accepts arbitrary separators, dates, and shorter or compact times.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) < 19 or value[10] not in 'Tt ' or value[13] != ':' or value[16] != ':':
        return None
    if value.endswith('z'):
        value = value[:-1] + 'Z'
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc)


# If these fields are missing or empty, the service check
# will fail inconditionnaly. Fields taken from
# https://godoc.org/k8s.io/client-go/tools/leaderelection/resourcelock#LeaderElectionRecord
REQUIRED_FIELDS = [
    ("holderIdentity", "no current leader recorded"),
    ("leaseDurationSeconds", "no lease duration set"),
    ("renewTime", "no renew time set"),
    ("acquireTime", "no acquire time recorded"),
]


class ElectionRecordAnnotation(ElectionRecord):
    def __init__(self, record_kind, record_string):
        super(ElectionRecordAnnotation, self).__init__()
        self._kind = record_kind
        self._record = json.loads(record_string)

    def validate(self):
        reason_prefix = "Invalid record: "
        # Test for required fields
        for field, message in REQUIRED_FIELDS:
            if field not in self._record or not self._record[field]:
                return False, reason_prefix + message

        if not self.renew_time:
            return False, reason_prefix + "bad format for renewTime field"
        if not self.acquire_time:
            return False, reason_prefix + "bad format for acquireTime field"

        # No issue, record is valid
        return True, None

    @property
    def leader_name(self):
        return self._record["holderIdentity"]

    @property
    def lease_duration(self):
        return int(self._record["leaseDurationSeconds"])

    @property
    def renew_time(self):
        return _parse_timestamp(self._record.get("renewTime"))

    @property
    def acquire_time(self):
        return _parse_timestamp(self._record.get("acquireTime"))

    @property
    def transitions(self):
        return self._record.get("leaderTransitions", 0)

    @property
    def kind(self):
        return self._kind


class ElectionRecordLease(ElectionRecord):
    def __init__(self, lease: dict[str, Any]):
        super(ElectionRecordLease, self).__init__()
        self._lease = lease.get('spec')

    def validate(self):
        return isinstance(self._lease, dict), None

    @property
    def leader_name(self):
        return self._lease.get('holderIdentity')

    @property
    def lease_duration(self):
        return self._lease.get('leaseDurationSeconds')

    @property
    def renew_time(self):
        return _parse_timestamp(self._lease.get('renewTime'))

    @property
    def acquire_time(self):
        return _parse_timestamp(self._lease.get('acquireTime'))

    @property
    def transitions(self):
        return self._lease.get('leaseTransitions')

    @property
    def kind(self):
        return "lease"
