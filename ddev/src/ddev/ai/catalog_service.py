# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
import hashlib
import tempfile
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ValidationError

from ddev.ai.agent.exceptions import AgentError
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.connections import GatewayConnection
from ddev.ai.runtime.gateway_auth import DD_AUTH_INSTALL_HELP, GatewayAuthError, GatewayTokenProducer
from ddev.ai.runtime.gateway_catalog import CATALOG_URL, GatewayModelId, fetch_gateway_model_ids
from ddev.ai.runtime.gateway_transport import TOGO_ML_APP_ID
from ddev.utils.dd_auth import DEFAULT_DOMAIN

CATALOG_MAX_AGE = timedelta(days=1)


class CatalogSnapshot(BaseModel, frozen=True):
    fetched_at: AwareDatetime
    ids: tuple[GatewayModelId, ...]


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

    async def list_models(self, events: RunEvents, *, refresh: bool = False) -> CatalogListing:
        """Fetch on demand, falling back to the last snapshot if the Gateway is unreachable."""
        if self._registry.requested_route is Route.DIRECT:
            return self._listing(None)
        snapshot = await asyncio.to_thread(self._read)
        cached = self._listing(snapshot)
        if not refresh and snapshot is not None and not cached.stale:
            return cached
        try:
            snapshot = await _fetch_gateway_catalog(events)
        except (AgentError, RunAbortError) as error:
            return replace(self._listing(snapshot), error=str(error))
        try:
            await asyncio.to_thread(self._save, snapshot)
        except OSError:
            return self._listing(snapshot, error="Could not save the AI Gateway model catalog.")
        return self._listing(snapshot)

    def _read(self) -> CatalogSnapshot | None:
        try:
            return CatalogSnapshot.model_validate_json(self._cache.read_bytes())
        except (OSError, ValidationError):
            return None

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
    connection = GatewayConnection(tokens)
    try:
        await tokens.token_for("", startup=True)
        ids = await fetch_gateway_model_ids(connection)
        return CatalogSnapshot(fetched_at=datetime.now(UTC), ids=tuple(sorted(ids)))
    finally:
        tokens.clear()
        await connection.aclose()
