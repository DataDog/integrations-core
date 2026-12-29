# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datadog_checks.base.utils.azure import AzureAccessToken

DEFAULT_PERMISSION_SCOPE = "https://ossrdbms-aad.database.windows.net/.default"

AZURE_AUTH_TYPES = ('managed_identity', 'workload_identity')
AZURE_DEFAULT_AUTH_TYPE = 'managed_identity'


def generate_azure_token(
    auth_type: str,
    client_id: str | None = None,
    tenant_id: str | None = None,
    identity_scope: str | None = None,
) -> AzureAccessToken:
    from datadog_checks.base.utils.azure import get_azure_access_token

    workload_identity = auth_type == 'workload_identity'
    return get_azure_access_token(
        identity_scope or DEFAULT_PERMISSION_SCOPE,
        client_id=client_id,
        tenant_id=tenant_id if workload_identity else None,
        workload_identity=workload_identity,
    )
