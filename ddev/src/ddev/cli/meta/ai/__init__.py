# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""
``ddev meta ai`` command group.

Launches the Togo interface for browsing, configuring, running, and resuming
AI flows.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import click

from ddev.cli.meta.ai.diagnostics import auth_group, models_group

if TYPE_CHECKING:
    from ddev.ai.agent.registry import AgentProviderRegistry
    from ddev.ai.config.engine import ConfigurationEngine
    from ddev.ai.phases.registry import PhaseRegistry
    from ddev.cli.application import Application


# The command name is set explicitly to `ai` so the function can be named `ai_group`,
# avoiding a clash with the `ddev.cli.meta.ai` package when imported into `ddev.cli.meta`.
@click.group('ai', short_help='Open the Togo AI flow interface', invoke_without_command=True)
@click.pass_context
def ai_group(ctx: click.Context) -> None:
    """Browse, configure, and run AI flows in Togo."""
    if ctx.invoked_subcommand is None:
        launch_togo(ctx.obj)


@ai_group.group('togo', invoke_without_command=True)
@click.pass_context
def togo_group(ctx: click.Context) -> None:
    """Open Togo or diagnose model access."""
    if ctx.invoked_subcommand is None:
        launch_togo(ctx.obj)


togo_group.add_command(models_group)
togo_group.add_command(auth_group)


def flow_engine(
    app: Application, provider_registry: AgentProviderRegistry
) -> tuple[ConfigurationEngine, PhaseRegistry]:
    from ddev.ai.config.engine import ConfigurationEngine
    from ddev.ai.constants import CORE_FLOWS_DIR, CORE_PHASES_DIR, CORE_PHASES_PACKAGE
    from ddev.ai.phases.registry import PhaseRegistry

    phase_registry = PhaseRegistry()
    phase_registry.register_from(CORE_PHASES_DIR, CORE_PHASES_PACKAGE)
    engine = ConfigurationEngine(
        core_dir=CORE_FLOWS_DIR,
        user_dirs=app.config.ai.flow_dirs,
        phase_registry=phase_registry,
        provider_registry=provider_registry,
    )
    return engine, phase_registry


def launch_togo(app: Application) -> None:
    from ddev.ai.agent.registry import build_agent_provider_registry
    from ddev.ai.config.errors import ConfigError
    from ddev.cli.meta.ai.tui.app import TogoApp

    try:
        provider_registry = build_agent_provider_registry(app.config.ai)
        engine, phase_registry = flow_engine(app, provider_registry)
    except (ConfigError, ValueError) as error:
        app.abort(str(error), markup=False)

    togo = TogoApp(
        engine=engine,
        phase_registry=phase_registry,
        provider_registry=provider_registry,
        ddev_app=app,
    )
    httpx_logger = logging.getLogger('httpx')
    previous_level = httpx_logger.level
    httpx_logger.setLevel(logging.WARNING)
    try:
        togo.run()
    finally:
        httpx_logger.setLevel(previous_level)
