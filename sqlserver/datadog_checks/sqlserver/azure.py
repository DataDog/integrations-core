# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import struct

DEFAULT_PERMISSION_SCOPE = "https://database.windows.net/.default"
TOKEN_ENCODING = "UTF-16-LE"


def generate_managed_identity_token(client_id: str, identity_scope: str | None = None) -> bytes:
    """Format an Azure managed identity access token for the ODBC driver."""
    from datadog_checks.base.utils.azure import get_azure_access_token

    token = get_azure_access_token(identity_scope or DEFAULT_PERMISSION_SCOPE, client_id=client_id)
    token_bytes = token.token.encode(TOKEN_ENCODING)
    token_struct = struct.pack(f'<I{len(token_bytes)}s', len(token_bytes), token_bytes)

    return token_struct
