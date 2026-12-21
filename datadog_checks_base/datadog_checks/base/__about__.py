# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
# Before releasing the next major version, merge a separate PR, ahead of the release PR, that removes what is
# deprecated for removal in it, with a `.removed` changelog entry:
# - `utils/date.py`: the `parse_rfc3339` fallback for timestamps that are not valid RFC 3339, `UTC` and
#   `TimezoneInfo`. That PR also deletes `test_deprecations_are_removed_in_the_next_major` in
#   `tests/base/utils/test_date.py`, which fails the release if this is forgotten.
__version__ = "39.1.0"
