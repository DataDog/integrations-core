# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from collections.abc import Mapping
from dataclasses import dataclass

from ddev.ai.agent.exceptions import AgentAPIError, AgentError, ModelAccessError
from ddev.ai.agent.provider import ModelAccessCheck
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import AgentConfig
from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.manifest import RunRoute
from ddev.ai.runtime.preflight import RunPreflight
from ddev.config.model import ConfigurationError


@dataclass(frozen=True)
class AgentAccess:
    agent: str
    model: str
    check: ModelAccessCheck


@dataclass(frozen=True)
class AgentAccessFailure:
    agent: str
    model: str
    status: int


@dataclass(frozen=True)
class AuthReport:
    requested: Route
    route: RunRoute | None
    checks: tuple[AgentAccess, ...] = ()
    failures: tuple[AgentAccessFailure, ...] = ()
    error: str | None = None

    @property
    def verified(self) -> bool:
        return (
            self.error is None
            and not self.failures
            and bool(self.checks)
            and all(result.check.model_confirmed for result in self.checks)
        )


class AuthService:
    """Check a selection on an isolated connection, using the run's startup policy."""

    def __init__(self, registry: AgentProviderRegistry) -> None:
        self._registry = registry

    def agents_for_models(self, models: tuple[str, ...]) -> dict[str, AgentConfig]:
        context = {"provider_registry": self._registry}
        if models:
            return {
                model: AgentConfig.model_validate({"model": model, "max_tokens": 1}, context=context)
                for model in models
            }
        return {
            provider: AgentConfig.model_validate(
                {"provider": provider, "model": model, "max_tokens": 1}, context=context
            )
            for provider, model in self._registry.default_models().items()
        }

    async def check(self, agents: Mapping[str, AgentConfig], events: RunEvents) -> AuthReport:
        requested = self._registry.requested_route
        preflight = RunPreflight(self._registry, events)
        route = None
        checks: list[AgentAccess] = []
        failures: list[AgentAccessFailure] = []
        problem = None
        try:
            route = await preflight.prepare(agents, lambda _: None)
            seen: dict[tuple[str, str], ModelAccessCheck | int] = {}
            for name, config in agents.items():
                try:
                    bound = preflight.agents[name]
                    if bound.resolved_model is None:
                        raise ValueError("The agent's model was not bound.")
                    canonical = bound.resolved_model.canonical
                    key = config.provider, canonical
                    if key not in seen:
                        seen[key] = await _probe_binding(preflight, bound, route=route.effective)
                    outcome = seen[key]
                    if isinstance(outcome, int):
                        failures.append(AgentAccessFailure(name, canonical, outcome))
                    else:
                        checks.append(AgentAccess(name, canonical, outcome))
                except (AgentError, RunAbortError, ValueError) as error:
                    problem = f"Agent {name!r} ({config.model!r}): {error}"
                    break
        except (ValueError, RunAbortError, ConfigurationError) as error:
            problem = str(error)
        finally:
            await preflight.close()
        return AuthReport(requested, route, tuple(checks), tuple(failures), problem)


async def _probe_binding(preflight: RunPreflight, config: AgentConfig, *, route: Route) -> ModelAccessCheck | int:
    try:
        return await preflight.check_access(config)
    except (AgentAPIError, ModelAccessError) as error:
        status = error.status_code
        if status in (400, 404, 422) or (route is Route.DIRECT and status == 403):
            return status
        raise
