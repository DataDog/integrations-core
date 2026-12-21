# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from email.parser import BytesParser
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
import httpx

from ddev.event_bus.exceptions import MessageProcessingError, ProcessorHookError
from ddev.event_bus.orchestrator import AsyncProcessor, BaseMessage, EventBusOrchestrator
from ddev.utils.github_async.retry import RETRYABLE_SERVER_STATUSES, SAFE_RETRY, RetryPolicy, retry_attempts

if TYPE_CHECKING:
    from ddev.repo.core import Repository

# Names claimed on PyPI that must stay published as placeholders even though the command cannot
# select them from the repository: integrations that were later removed, and the build-time
# dependency provider, which the repository marks as not an integration.
KEPT_PLACEHOLDER_NAMES = (
    'datadog-datadog-csi-driver',
    'datadog-oracle',
    'datadog-snowflake',
    'datadog-tokumx',
    'datadog-datadog_checks_dependency_provider',
)

MAX_CONCURRENCY = 4

logger = logging.getLogger(__name__)


def _placeholder_package_names(repo: Repository) -> dict[str, str]:
    """Map each git-tracked integration name to the PyPI package name it claims as a placeholder.

    Only integrations are claimed; the repository configuration marks non-integration packages
    (`ddev`, `datadog-checks-*`, the dependency provider) accordingly. Untracked directories are
    ignored so local runs cannot claim PyPI names for uncommitted scratch folders.
    """
    tracked = {
        path.split('/', 1)[0]
        for path in repo.git.capture('ls-files', '--', '*/pyproject.toml').splitlines()
        if path.count('/') == 1
    }
    names: dict[str, str] = {}
    for integration in repo.integrations.iter_packages(['all']):
        if integration.is_integration and integration.name in tracked:
            names[integration.name] = integration.project_metadata['project']['name']
    return names


def _resolve_placeholder_name(requested: str, package_names: dict[str, str]) -> str | None:
    """Resolve a user-requested name to its PyPI package name.

    Accepts an integration name (`n8n`), its dashed variant, or the package name itself
    (`datadog-n8n`), as well as the names of retired placeholders. Matching follows PyPI's
    name normalization: case is ignored, and dashes and underscores are equivalent.
    """
    normalized = requested.replace('_', '-').lower()
    for integration_name, package_name in package_names.items():
        if normalized in (integration_name.replace('_', '-'), package_name.replace('_', '-').lower()):
            return package_name
    for retired_name in KEPT_PLACEHOLDER_NAMES:
        if normalized == retired_name.replace('_', '-').lower():
            return retired_name
    return None


async def _needs_placeholder(name: str, client: httpx.AsyncClient, policy: RetryPolicy) -> bool:
    """Return whether `name` is missing on PyPI or still at the empty 0.0.1 placeholder."""
    async for attempt in retry_attempts(policy, policy.should_retry):
        with attempt:
            response = await client.get(f'https://pypi.org/pypi/{name}/json', timeout=30)
            if response.status_code == 404:
                return True
            response.raise_for_status()
            return response.json()['info']['version'] == '0.0.1'
    raise RuntimeError(f'PyPI check exhausted retries for {name}')


def _api_token(prompt: Callable[..., str], interactive: Callable[[], bool]) -> str | None:
    """Read a plain PyPI API token from the environment, or prompt for one in a terminal.

    The token is deliberately never a command-line flag so it cannot leak through shell history.
    """
    token = os.environ.get('DDEV_PYPI_TOKEN')
    if token:
        return token
    if interactive():
        return prompt('PyPI API token: ', hide_input=True)
    return None


async def _mint_oidc_token(client: httpx.AsyncClient, policy: RetryPolicy) -> str:
    """Exchange a fresh GitHub Actions OIDC token for a short-lived PyPI upload token.

    Trusted publishing: each exchange turns at most one pending publisher into a project and the
    minted token expires after 15 minutes, so every package mints its own token. Each retry fetches
    a fresh GitHub OIDC token because PyPI rejects reused tokens.
    """
    request_url = os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']
    request_token = os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']
    async for attempt in retry_attempts(policy, policy.should_retry):
        with attempt:
            response = await client.get(
                request_url,
                # The runner's token URL already carries query parameters; httpx would replace them if
                # passed through `params`.
                params={**httpx.URL(request_url).params, 'audience': 'pypi'},
                headers={'Authorization': f'bearer {request_token}'},
                timeout=30,
            )
            response.raise_for_status()
            response = await client.post(
                'https://pypi.org/_/oidc/mint-token',
                json={'token': response.json()['value']},
                timeout=30,
            )
            if response.status_code in RETRYABLE_SERVER_STATUSES:
                response.raise_for_status()
            if response.status_code != 200:
                raise RuntimeError(f'PyPI refused to mint an upload token for this workflow: {response.text}')
            return response.json()['token']
    raise RuntimeError('PyPI OIDC mint exhausted retries')


def _build_placeholder(name: str, workdir: Path, run: Callable[..., Any]) -> Path:
    """Build the placeholder wheel for `name` in `workdir` and return its path."""
    module = name.replace('-', '_')
    project_dir = workdir / name
    docs_url = 'https://docs.datadoghq.com/agent/guide/integration-management/?tab=linux#install'
    # PyPI deletes empty placeholder packages under its name-retention policy, so the placeholders
    # carry a README and an import-time pointer instead of being empty wheels.
    readme = (
        'Datadog reserves this name to protect users from typosquatting and dependency confusion. '
        'It is not a Datadog integration.\n'
        '\n'
        'Datadog integrations are installed and managed with the Datadog Agent, not with pip:\n'
        f'{docs_url}'
    )
    module_source = (
        f'print("This package only reserves its name on PyPI. It is not a Datadog integration. Datadog '
        f'integrations are installed with the Datadog Agent: {docs_url}")\n'
    )
    # The version must stay above 0.0.1: PyPI rejects re-uploading an already-published 0.0.1 wheel.
    pyproject = f'''[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{name}"
version = "0.0.2"
readme = "README.md"

[tool.hatch.build.targets.wheel]
only-include = ["{module}"]
'''
    (project_dir / module).mkdir(parents=True)
    (project_dir / 'README.md').write_text(readme)
    (project_dir / module / '__init__.py').write_text(module_source)
    (project_dir / 'pyproject.toml').write_text(pyproject)
    try:
        run(
            [sys.executable, '-m', 'hatchling', 'build', '-t', 'wheel', '-d', 'dist'],
            cwd=project_dir,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f'hatchling build failed for {name}: {e.stderr.decode(errors="replace")}') from e
    (wheel,) = (project_dir / 'dist').glob('*.whl')
    return wheel


async def _upload_placeholder(wheel: Path, token: str, client: httpx.AsyncClient, policy: RetryPolicy) -> bool:
    """Upload `wheel` to PyPI with `token`.

    Returns True when the wheel was accepted and False when PyPI reports the file already exists.
    Placeholders publish without provenance attestations: they are not consumed as dependencies.
    """
    wheel_bytes = wheel.read_bytes()
    with zipfile.ZipFile(wheel) as archive:
        (metadata_path,) = [entry for entry in archive.namelist() if entry.endswith('.dist-info/METADATA')]
        metadata = BytesParser().parsebytes(archive.read(metadata_path))

    data = {
        ':action': 'file_upload',
        'protocol_version': '1',
        'metadata_version': metadata['Metadata-Version'],
        'name': metadata['Name'],
        'version': metadata['Version'],
        'filetype': 'bdist_wheel',
        'pyversion': wheel.stem.split('-')[2],
        'sha256_digest': hashlib.sha256(wheel_bytes).hexdigest(),
        'description': metadata.get_payload(),
        'description_content_type': metadata['Description-Content-Type'],
    }
    async for attempt in retry_attempts(policy, policy.should_retry):
        with attempt:
            response = await client.post(
                'https://upload.pypi.org/legacy/',
                data=data,
                files={'content': (wheel.name, wheel_bytes, 'application/octet-stream')},
                auth=('__token__', token),
                timeout=60,
            )
            if response.status_code == 400 and (
                response.text.startswith('File already exists')
                or response.reason_phrase.startswith('File already exists')
            ):
                return False
            response.raise_for_status()
            return True
    raise RuntimeError(f'PyPI upload exhausted retries for {wheel.name}')


@dataclass
class PlaceholderReport:
    """What a `publish_placeholders` run selected, skipped, published, and failed at."""

    selected: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    published: set[str] = field(default_factory=set)
    failed: dict[str, Exception] = field(default_factory=dict)


@dataclass
class PlaceholderPorts:
    """The external dependencies of `publish_placeholders`, injectable for tests.

    The defaults run against real PyPI, GitHub Actions, and hatchling.
    """

    client_factory: Callable[[], httpx.AsyncClient] = field(default_factory=lambda: httpx.AsyncClient)
    run: Callable[..., Any] = field(default_factory=lambda: subprocess.run)
    prompt: Callable[..., str] = click.prompt
    interactive: Callable[[], bool] = lambda: sys.stdin.isatty() and sys.stdout.isatty()
    notify: Callable[[str, str], None] = lambda level, text: print(text)
    retry_policy: RetryPolicy = field(default_factory=lambda: SAFE_RETRY)


@dataclass
class PlaceholderMessage(BaseMessage):
    """The `id` is the PyPI project name."""


class PlaceholderProcessor(AsyncProcessor[PlaceholderMessage]):
    def __init__(
        self,
        report: PlaceholderReport,
        ports: PlaceholderPorts,
        client: httpx.AsyncClient,
        token: str | None,
        *,
        dry_run: bool,
        explicit_names: bool,
    ):
        super().__init__('placeholder-processor')
        self._report = report
        self._ports = ports
        self._client = client
        # A plain token uploads every package; without one, each package mints its own
        # short-lived token through trusted publishing.
        self._token = token
        self._dry_run = dry_run
        self._explicit_names = explicit_names
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    async def process_message(self, message: PlaceholderMessage) -> None:
        async with self._semaphore:
            if not await _needs_placeholder(message.id, self._client, self._ports.retry_policy):
                self._report.skipped.append(message.id)
                if self._explicit_names:
                    self._ports.notify('info', f'  skip {message.id} (already published)')
                return

            self._report.selected.append(message.id)
            if self._dry_run:
                return

            with tempfile.TemporaryDirectory(prefix=message.id) as workdir:
                wheel = await asyncio.to_thread(_build_placeholder, message.id, Path(workdir), self._ports.run)
                token = (
                    self._token
                    if self._token is not None
                    else await _mint_oidc_token(self._client, self._ports.retry_policy)
                )
                if await _upload_placeholder(wheel, token, self._client, self._ports.retry_policy):
                    self._report.published.add(message.id)
                    self._ports.notify('success', f'  ok {message.id}')
                else:
                    self._report.skipped.append(message.id)
                    self._ports.notify('info', f'  skip {message.id} (already exists on PyPI)')

    async def on_error(self, error: MessageProcessingError | ProcessorHookError) -> None:
        self._report.failed[error.message.id] = error.original_exception
        self._ports.notify('error', f'  FAIL {error.message.id}: {error.original_exception}')


class PlaceholderOrchestrator(EventBusOrchestrator):
    def __init__(
        self,
        names: list[str],
        report: PlaceholderReport,
        processor: PlaceholderProcessor,
        client: httpx.AsyncClient,
        ports: PlaceholderPorts,
        *,
        dry_run: bool,
    ):
        super().__init__(logger=logger, max_timeout=3600.0, grace_period=0)
        self._names = names
        self._report = report
        self._client = client
        self._ports = ports
        self._dry_run = dry_run
        self.register_processor(processor, [PlaceholderMessage])

    async def on_initialize(self) -> None:
        for name in self._names:
            self.submit_message(PlaceholderMessage(id=name))

    async def on_message_received(self, message: BaseMessage) -> None:
        """Required hook; per-package logging comes from the processor instead."""

    async def on_finalize(self, exception: Exception | None) -> None:
        await self._client.aclose()
        self._report.selected.sort()
        self._report.skipped.sort()
        if exception is not None:
            self._ports.notify('error', f'Error publishing placeholders: {exception}')
        if not self._dry_run and (self._report.selected or self._report.failed):
            self._ports.notify('info', f'Published {len(self._report.published)}, failed {len(self._report.failed)}')


def publish_placeholders(
    repo: Repository,
    names: tuple[str, ...] = (),
    dry_run: bool = False,
    ports: PlaceholderPorts | None = None,
) -> PlaceholderReport:
    """Publish placeholder packages to PyPI.

    With NAMES, publish only those integrations; each name may be an integration name (n8n) or a
    package name (datadog-n8n), and packages whose PyPI release is newer than the empty 0.0.1
    placeholder are skipped. Without NAMES, publish every package whose PyPI release is missing
    or still the empty 0.0.1 placeholder, including the names that no longer belong to an
    integration (retired names and the build-time dependency provider).

    Authentication: a plain token comes from the DDEV_PYPI_TOKEN environment variable or `prompt`;
    without one, each package mints its own short-lived token through GitHub trusted publishing,
    raising ValueError when neither is available.

    With dry_run, report what would be published without building or uploading anything.
    """
    ports = ports or PlaceholderPorts()
    package_names = _placeholder_package_names(repo)
    if names:
        resolved_names = []
        for requested in names:
            resolved = _resolve_placeholder_name(requested, package_names)
            if resolved is None:
                raise ValueError(f'Unknown integration or package name: {requested}')
            resolved_names.append(resolved)
        resolved_names = sorted(set(resolved_names))
    else:
        resolved_names = sorted(set(package_names.values()) | set(KEPT_PLACEHOLDER_NAMES))

    token: str | None = None
    if not dry_run:
        token = _api_token(ports.prompt, ports.interactive)
        oidc_publishing = (
            'ACTIONS_ID_TOKEN_REQUEST_URL' in os.environ and 'ACTIONS_ID_TOKEN_REQUEST_TOKEN' in os.environ
        )
        if token is None and not oidc_publishing:
            raise ValueError(
                'No PyPI API token available: set DDEV_PYPI_TOKEN, enter one at the prompt, '
                'or run in GitHub Actions with trusted publishing.'
            )

    report = PlaceholderReport()
    ports.notify('info', f'Checking {len(resolved_names)} names on PyPI...')
    client = ports.client_factory()
    processor = PlaceholderProcessor(report, ports, client, token, dry_run=dry_run, explicit_names=bool(names))
    orchestrator = PlaceholderOrchestrator(resolved_names, report, processor, client, ports, dry_run=dry_run)
    orchestrator.run()
    if orchestrator.shutdown_request is not None:
        # A stopped run misses the success and error hooks of whatever was still in flight, so
        # its report cannot be trusted as an outcome.
        raise ValueError(f'Publishing placeholders stopped: {orchestrator.shutdown_request.kind.name.lower()}')
    return report
