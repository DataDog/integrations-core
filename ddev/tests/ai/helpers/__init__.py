# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json


def parse_result(data: str) -> tuple[dict, str | None]:
    """Split a tool result into its metadata and the inline body, or None when it was not inlined."""
    metadata, _, body = data.partition("\n\n")
    fields = json.loads(metadata)
    return fields, body if fields["body_inline"] else None
