# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

# Here you can include additional config validators or transformers
#
# def initialize_instance(values, **kwargs):
#     if 'my_option' not in values and 'my_legacy_option' in values:
#         values['my_option'] = values['my_legacy_option']
#     if values.get('my_number') > 10:
#         raise ValueError('my_number max value is 10, got %s' % str(values.get('my_number')))
#
#     return values

import re


# Match the Agent's RFC 1123 rules in pkg/util/hostname/validate/validate.go.
def hostname_syntax_error(hostname: str) -> str | None:
    for label in hostname.split('.'):
        if not label:
            return 'RFC 1123 hostname labels cannot be empty'
        if label.startswith('-') or label.endswith('-'):
            return 'RFC 1123 hostname labels cannot start or end with a hyphen'
        if not re.fullmatch(r'[a-zA-Z0-9-]+', label):
            return 'RFC 1123 hostname labels can contain only ASCII letters, digits and hyphens'
    return None


def instance_node_hostname_suffix(value: object, **kwargs: object) -> object:
    if isinstance(value, str) and value:
        # The suffix can extend the node's first label rather than start with a dot.
        if error := hostname_syntax_error('a' + value):
            raise ValueError(f'Invalid node_hostname_suffix {value!r}: {error}')
    return value
