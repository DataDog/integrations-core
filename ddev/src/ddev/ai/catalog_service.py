# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
import hashlib
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

import httpx2
from pydantic import AwareDatetime, BaseModel, ValidationError, field_validator

from ddev.ai.agent.exceptions import AgentConnectionError, AgentError
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.connections import GatewayConnection
from ddev.ai.runtime.gateway_auth import DD_AUTH_INSTALL_HELP, GatewayAuthError, GatewayTokenProducer
from ddev.ai.runtime.gateway_transport import GATEWAY_BASE_URL, TOGO_ML_APP_ID
from ddev.ai.runtime.preflight import gateway_startup_probe
from ddev.utils.dd_auth import DEFAULT_DOMAIN

CATALOG_URL = f"{GATEWAY_BASE_URL}/models"
CATALOG_TIMEOUT = 15
CATALOG_MAX_AGE = timedelta(hours=24)


class GatewayModel(BaseModel):
    id: str


class GatewayModelList(BaseModel):
    data: list[GatewayModel]


class CatalogSnapshot(BaseModel, frozen=True):
    fetched_at: AwareDatetime
    ids: tuple[str, ...]

    @field_validator("ids")
    @classmethod
    def validate_ids(cls, ids: tuple[str, ...]) -> tuple[str, ...]:
        if any(not model_id or not model_id.isprintable() or any(c.isspace() for c in model_id) for model_id in ids):
            raise ValueError("Invalid model ID")
        return tuple(sorted(set(ids)))


@dataclass(frozen=True)
class CatalogScope:
    endpoint: str
    caller: str
    credential_source: str
    org_domain: str

    def cache_path(self, cache_dir: Path) -> Path:
        scope = "\0".join((self.endpoint, self.caller, self.credential_source, self.org_domain))
        digest = hashlib.sha256(scope.encode()).hexdigest()
        return cache_dir / f"{digest}.json"


GATEWAY_CATALOG_SCOPE = CatalogScope(CATALOG_URL, TOGO_ML_APP_ID, "dd-auth", DEFAULT_DOMAIN)


class SupportStatus(StrEnum):
    SUPPORTED = "supported"
    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class CatalogEntry:
    canonical: str | None
    aliases: tuple[str, ...]
    provider: str | None
    protocol: str | None
    wire_id: str | None
    context_window: int | None
    max_input_tokens: int | None
    max_output_tokens: int | None
    status: SupportStatus
    reason: str | None = None


@dataclass(frozen=True)
class CatalogListing:
    route: Route
    entries: tuple[CatalogEntry, ...]
    fetched_at: datetime | None = None
    age: timedelta | None = None
    error: str | None = None

    @property
    def stale(self) -> bool:
        return self.age is not None and self.age >= CATALOG_MAX_AGE


class ModelCatalogService:
    """Merge advertised IDs with the registered catalog, without changing model resolution."""

    def __init__(self, registry: AgentProviderRegistry, cache_dir: Path) -> None:
        self._registry = registry
        self._cache = GATEWAY_CATALOG_SCOPE.cache_path(cache_dir)

    def list_models(self) -> CatalogListing:
        """Read the current route's catalog without acquiring a credential."""
        if self._registry.requested_route is Route.DIRECT:
            return self._listing(None)
        try:
            snapshot = CatalogSnapshot.model_validate_json(self._cache.read_bytes())
        except FileNotFoundError:
            return self._listing(None)
        except (OSError, ValidationError):
            return self._listing(None, error="Could not read the cached AI Gateway model catalog. Refresh it to retry.")
        return self._listing(snapshot)

    async def refresh(self, events: RunEvents) -> CatalogListing:
        """Replace the current scope only after a complete, valid response."""
        if self._registry.requested_route is Route.DIRECT:
            return self._listing(None, error="Live model discovery is only available on the AI Gateway route.")
        try:
            snapshot = await _fetch_gateway_catalog(events)
            await asyncio.to_thread(self._save, snapshot)
        except (AgentError, RunAbortError) as error:
            return await asyncio.to_thread(self._listing_after_failure, str(error))
        except OSError:
            return await asyncio.to_thread(self._listing_after_failure, "Could not save the AI Gateway model catalog.")
        return self._listing(snapshot)

    def _listing_after_failure(self, message: str) -> CatalogListing:
        listing = self.list_models()
        error = f"{message} {listing.error}" if listing.error else message
        return CatalogListing(listing.route, listing.entries, listing.fetched_at, listing.age, error)

    def _save(self, snapshot: CatalogSnapshot) -> None:
        self._cache.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self._cache.parent, delete=False) as file:
            target = Path(file.name)
            try:
                file.write(snapshot.model_dump_json().encode())
                file.close()
                target.replace(self._cache)
            finally:
                target.unlink(missing_ok=True)

    def _listing(self, snapshot: CatalogSnapshot | None, *, error: str | None = None) -> CatalogListing:
        route = self._registry.requested_route
        resolver = self._registry.model_resolver
        ids = set(snapshot.ids) if snapshot is not None else set()
        known_ids = set()
        aliases = defaultdict(list)
        for alias, canonical in sorted(resolver.aliases.items()):
            aliases[canonical].append(alias)
        entries = []
        for canonical, model in sorted(resolver.models.items()):
            binding = model.bindings.get(route)
            wire_id = binding.model if binding else None
            if wire_id is not None:
                known_ids.add(wire_id)
            status, reason = self._support(binding is not None, model.provider, snapshot is not None, wire_id in ids)
            entries.append(
                CatalogEntry(
                    canonical,
                    tuple(aliases[canonical]),
                    model.provider,
                    binding.protocol if binding else None,
                    wire_id,
                    model.context_window,
                    model.max_input_tokens,
                    model.max_output_tokens,
                    status,
                    reason,
                )
            )
        entries.extend(
            CatalogEntry(
                None, (), None, None, wire_id, None, None, None, SupportStatus.UNSUPPORTED, "No curated Togo binding."
            )
            for wire_id in sorted(ids - known_ids)
        )
        fetched_at = snapshot.fetched_at if snapshot is not None else None
        age = max(datetime.now(UTC) - fetched_at, timedelta(0)) if fetched_at is not None else None
        return CatalogListing(route, tuple(entries), fetched_at, age, error)

    def _support(
        self, has_binding: bool, provider: str, has_snapshot: bool, advertised: bool
    ) -> tuple[SupportStatus, str | None]:
        if not has_binding:
            return SupportStatus.UNSUPPORTED, f"No {self._registry.requested_route} binding."
        if not self._registry.contains(provider):
            return SupportStatus.UNSUPPORTED, f"No adapter is registered for {provider}."
        if has_snapshot and not advertised:
            return SupportStatus.UNAVAILABLE, "Not advertised in the last Gateway catalog."
        if has_snapshot:
            return SupportStatus.SUPPORTED, "Advertised by the Gateway; inference access not checked."
        return SupportStatus.SUPPORTED, "Curated binding; inference access not checked."


async def _fetch_gateway_catalog(events: RunEvents) -> CatalogSnapshot:
    tokens = GatewayTokenProducer(events)
    if not tokens.available:
        raise GatewayAuthError(DD_AUTH_INSTALL_HELP)
    connection = GatewayConnection(tokens, token_for_probe=tokens.token_for_probe)

    async def fetch() -> CatalogSnapshot:
        try:
            async with (
                asyncio.timeout(CATALOG_TIMEOUT),
                httpx2.AsyncClient(
                    transport=connection.catalog_transport(), follow_redirects=False, trust_env=False
                ) as client,
            ):
                response = await client.get(CATALOG_URL)
        except (TimeoutError, httpx2.TimeoutException):
            raise AgentConnectionError("AI Gateway catalog request timed out.", timed_out=True) from None
        except httpx2.RequestError:
            raise AgentConnectionError("AI Gateway catalog connection failed.") from None
        try:
            advertised = GatewayModelList.model_validate_json(response.content)
            return CatalogSnapshot(fetched_at=datetime.now(UTC), ids=tuple(model.id for model in advertised.data))
        except ValidationError:
            raise GatewayAuthError("The AI Gateway returned an invalid model catalog.") from None

    try:
        return await gateway_startup_probe(tokens, fetch)
    finally:
        tokens.clear()
        await connection.aclose()
