# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from typing import Annotated

import httpx2
from pydantic import AfterValidator, BaseModel, ValidationError

from ddev.ai.agent.exceptions import AgentConnectionError
from ddev.ai.runtime.connections import GatewayConnection
from ddev.ai.runtime.gateway_auth import GatewayAuthError
from ddev.ai.runtime.gateway_transport import GATEWAY_BASE_URL

CATALOG_URL = f"{GATEWAY_BASE_URL}/models"
CATALOG_TIMEOUT = 15


def _validate_model_id(model_id: str) -> str:
    if not model_id or not model_id.isprintable() or any(c.isspace() for c in model_id):
        raise ValueError("Invalid model ID")
    return model_id


GatewayModelId = Annotated[str, AfterValidator(_validate_model_id)]


class GatewayModel(BaseModel):
    id: GatewayModelId


class GatewayModelList(BaseModel):
    data: list[GatewayModel]


async def fetch_gateway_model_ids(connection: GatewayConnection) -> frozenset[str]:
    """Fetch advertised IDs over a connection whose Gateway credential was acquired at startup."""
    try:
        async with httpx2.AsyncClient(
            transport=connection.catalog_transport(), follow_redirects=False, trust_env=False
        ) as client:
            response = await client.get(CATALOG_URL, timeout=CATALOG_TIMEOUT)
    except httpx2.TimeoutException:
        raise AgentConnectionError("AI Gateway catalog request timed out.", timed_out=True) from None
    except httpx2.RequestError:
        raise AgentConnectionError("AI Gateway catalog connection failed.") from None
    except AgentConnectionError as error:
        if error.timed_out:
            raise AgentConnectionError("AI Gateway catalog request timed out.", timed_out=True) from None
        raise
    try:
        return frozenset(model.id for model in GatewayModelList.model_validate_json(response.content).data)
    except ValidationError:
        raise GatewayAuthError("The AI Gateway returned an invalid model catalog.") from None
