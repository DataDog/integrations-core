# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import math
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import urlparse

from datadog_checks.base import AgentCheck
from datadog_checks.base.types import InitConfigType, InstanceType
from datadog_checks.base.utils.http_exceptions import HTTPClientError, HTTPClientSSLError, HTTPClientStatusError

from .config_models import ConfigMixin

SECONDS_PER_DAY = 86400
PLUGIN_TEXT_LIMIT = 64 * 1024
SUBMISSION_CACHE_SIZE = 200000
CHECKPOINT_CACHE_KEY = 'checkpoint'
FULL_RESYNC_CACHE_KEY = 'last_full_resync'

# TODO(T9): Confirm the resource type name against the final REDAPL/Cloud Security contract.
RESOURCE_TYPE = 'tenable_sc_finding'

# TODO(T9): Validate this provisional field allow-list against sanitized output from a real SC.
FINDING_PATHS = (
    'pluginID',
    'pluginName',
    'family.id',
    'family.name',
    'family.type',
    'severity.id',
    'severity.name',
    'ip',
    'dnsName',
    'netbiosName',
    'macAddress',
    'uuid',
    'hostUUID',
    'vulnUUID',
    'port',
    'protocol',
    'firstSeen',
    'lastSeen',
    'lastMitigated',
    'hasBeenMitigated',
    'cve',
    'xref',
    'stigSeverity',
    'checkType',
    'baseScore',
    'cvssV3BaseScore',
    'cvssV4BaseScore',
    'vprScore',
    'epssScore',
    'solution',
    'synopsis',
    'exploitAvailable',
    'patchPubDate',
    'pluginPubDate',
    'repository.id',
    'repository.name',
    'vulnUniqueness',
    'sc_host',
    'source_type',
)


def calculate_window_days(now: int, checkpoint: int | None, lookback_days: int, overlap_days: int) -> int:
    """Return the whole-day SC query window for an incremental run."""
    if checkpoint is None:
        return lookback_days
    elapsed_days = math.ceil(max(0, now - checkpoint) / SECONDS_PER_DAY)
    return min(lookback_days, elapsed_days + overlap_days)


def finding_key(sc_host: str, row: dict[str, Any]) -> str:
    """Build the stable finding key, using the documented non-universal repository fallback."""
    repository_id = str((row.get('repository') or {}).get('id') or '')
    vuln_uuid = str(row.get('vulnUUID') or '')
    if vuln_uuid:
        return '|'.join((sc_host, repository_id, vuln_uuid))
    return '|'.join(
        (
            sc_host,
            repository_id,
            str(row.get('ip') or ''),
            str(row.get('dnsName') or ''),
            str(row.get('pluginID') or ''),
            str(row.get('port') or ''),
            str(row.get('protocol') or ''),
        )
    )


class TenableSecurityCenterCheck(AgentCheck, ConfigMixin):
    __NAMESPACE__ = 'tenable_sc'
    AGNOSTIC_HTTP_CLIENT = True

    def __init__(self, name: str, init_config: InitConfigType, instances: list[InstanceType]) -> None:
        super().__init__(name, init_config, instances)
        self._submitted: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._full_resync_in_progress = False

    def check(self, _: InstanceType) -> None:
        run_start = int(time.time())
        collection_start = time.monotonic()
        configured_url = str(self.config.url)
        sc_host = urlparse(configured_url).hostname or configured_url
        base_tags = [f'sc_host:{sc_host}']

        try:
            self._check_version(base_tags)
            checkpoint = self._read_timestamp(CHECKPOINT_CACHE_KEY)
            last_full_resync = self._read_timestamp(FULL_RESYNC_CACHE_KEY)
            full_resync_interval_hours = self.config.full_resync_interval_hours or 24
            finding_ttl_days = self.config.finding_ttl_days or 30
            lookback_days = self.config.lookback_days or 30
            overlap_days = self.config.overlap_days or 2
            full_resync = last_full_resync is None or run_start - last_full_resync >= full_resync_interval_hours * 3600
            window_days = (
                finding_ttl_days
                if full_resync
                else calculate_window_days(run_start, checkpoint, lookback_days, overlap_days)
            )
            refresh_unchanged = full_resync and not self._full_resync_in_progress
            rows, capped = self._collect_findings(window_days, sc_host, base_tags, refresh_unchanged=refresh_unchanged)
            self._submit_findings(rows, base_tags, refresh_unchanged=refresh_unchanged)
            self.gauge('collection.capped', int(capped), tags=base_tags)
            if capped:
                self._full_resync_in_progress = full_resync
                self.count('findings.truncated', 1, tags=base_tags)
            else:
                self._full_resync_in_progress = False
                self.write_persistent_cache(CHECKPOINT_CACHE_KEY, str(run_start))
                if full_resync:
                    self.write_persistent_cache(FULL_RESYNC_CACHE_KEY, str(run_start))
            self.gauge('api.up', 1, tags=base_tags)
            self.service_check('can_connect', self.OK, tags=base_tags)
        except HTTPClientError as error:
            self.gauge('api.up', 0, tags=base_tags)
            self.service_check('can_connect', self.CRITICAL, tags=base_tags, message=self._error_message(error))
        except (KeyError, TypeError, ValueError) as error:
            self.gauge('api.up', 0, tags=base_tags)
            self.service_check(
                'can_connect',
                self.CRITICAL,
                tags=base_tags,
                message=f'Tenable Security Center returned an invalid response: {error}',
            )
        finally:
            self.gauge('collection.duration', time.monotonic() - collection_start, tags=base_tags)

    def _check_version(self, tags: list[str]) -> None:
        payload = self._request_json('GET', '/rest/system', tags)
        response = payload.get('response', payload)
        version = response.get('version') if isinstance(response, dict) else None
        if not version:
            # TODO(T9): Confirm the `/rest/system` version field against a real SC response.
            self.log.warning('Tenable Security Center did not return a recognizable version field')
            return
        version_parts = tuple(int(part) for part in str(version).split('.')[:2])
        if version_parts < (5, 13):
            raise ValueError(f'Tenable Security Center 5.13 or later is required; found {version}')

    def _collect_findings(
        self,
        window_days: int,
        sc_host: str,
        tags: list[str],
        *,
        refresh_unchanged: bool = False,
    ) -> tuple[dict[str, tuple[dict[str, Any], str]], bool]:
        rows: dict[str, tuple[dict[str, Any], str]] = {}
        repositories: list[int | None] = list(self.config.repositories or ()) or [None]
        plugin_types = self.config.plugin_types or ('active', 'passive', 'compliance')
        page_size = self.config.page_size or 1000
        max_findings_per_run = self.config.max_findings_per_run or 200000
        source_types = ['cumulative']
        if self.config.collect_mitigated:
            source_types.append('patched')

        for repository_id in repositories:
            for plugin_type in plugin_types:
                for source_type in source_types:
                    offset = 0
                    while True:
                        payload = self._analysis_payload(source_type, plugin_type, repository_id, window_days, offset)
                        response = self._request_json('POST', '/rest/analysis', tags, json=payload)
                        body = response.get('response', response)
                        page = body.get('results') or []
                        returned = int(body.get('returnedRecords', len(page)))
                        total = int(body.get('totalRecords', returned))

                        for item in page:
                            row = dict(item)
                            row['sc_host'] = sc_host
                            row['source_type'] = source_type
                            key = finding_key(sc_host, row)
                            submission_token = self._submission_token(row)
                            if not refresh_unchanged and self._submitted.get(key) == submission_token:
                                continue
                            candidate_seen = self._seen_at(row, source_type)
                            current = rows.get(key)
                            if current is None or candidate_seen >= self._seen_at(current[0], current[1]):
                                rows[key] = (row, source_type)
                            if len(rows) >= max_findings_per_run:
                                return rows, True

                        offset += returned
                        if returned < page_size or offset >= total or returned == 0:
                            break

        return rows, False

    def _analysis_payload(
        self,
        source_type: str,
        plugin_type: str,
        repository_id: int | None,
        window_days: int,
        offset: int,
    ) -> dict[str, Any]:
        timestamp_filter = 'lastMitigated' if source_type == 'patched' else 'lastSeen'
        severities = self.config.severities or ()
        page_size = self.config.page_size or 1000
        filters: list[dict[str, Any]] = [
            {'filterName': timestamp_filter, 'operator': '=', 'value': f'0:{window_days}'},
            {
                'filterName': 'severity',
                'operator': '=',
                'value': ','.join(str(getattr(severity, 'root', severity)) for severity in severities),
            },
            {'filterName': 'pluginType', 'operator': '=', 'value': plugin_type},
        ]
        if repository_id is not None:
            filters.append({'filterName': 'repository', 'operator': '=', 'value': {'id': repository_id}})
        return {
            'type': 'vuln',
            'sourceType': source_type,
            'query': {
                'type': 'vuln',
                'tool': 'vulndetails',
                'startOffset': offset,
                'endOffset': offset + page_size,
                'filters': filters,
            },
        }

    def _submit_findings(
        self,
        rows: dict[str, tuple[dict[str, Any], str]],
        base_tags: list[str],
        *,
        refresh_unchanged: bool = False,
    ) -> None:
        for key, (row, source_type) in rows.items():
            submission_token = self._submission_token(row)
            if not refresh_unchanged and self._submitted.get(key) == submission_token:
                continue
            if not self.config.include_plugin_output:
                row.pop('pluginText', None)
            elif isinstance(row.get('pluginText'), str) and len(row['pluginText']) > PLUGIN_TEXT_LIMIT:
                row['pluginText'] = row['pluginText'][:PLUGIN_TEXT_LIMIT]
                self.count('findings.truncated', 1, tags=base_tags)

            seen_at = self._seen_at(row, source_type)
            paths = list(FINDING_PATHS)
            if self.config.include_plugin_output:
                paths.append('pluginText')
            self.submit_generic_resource(
                type=RESOURCE_TYPE,
                key=key,
                fields=row,
                include={'paths': paths},
                seen_at=seen_at,
                expire_at=seen_at + (self.config.finding_ttl_days or 30) * SECONDS_PER_DAY,
            )
            metric_tags = base_tags + [
                f'plugin_type:{(row.get("family") or {}).get("type") or "unknown"}',
                f'source_type:{source_type}',
                f'severity:{(row.get("severity") or {}).get("id") or "unknown"}',
            ]
            self.count('findings.submitted', 1, tags=metric_tags)
            self._remember_submission(key, submission_token)

    def _request_json(self, method: str, path: str, tags: list[str], **kwargs: Any) -> dict[str, Any]:
        started = time.monotonic()
        headers = {'x-apikey': f'accesskey={self.config.access_key}; secretkey={self.config.secret_key};'}
        try:
            url = f'{str(self.config.url).rstrip("/")}{path}'
            if method == 'GET':
                response = self.http.get(url, headers=headers, **kwargs)
            else:
                response = self.http.post(url, headers=headers, **kwargs)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError('expected a JSON object')
            return payload
        finally:
            self.gauge('api.request.duration', time.monotonic() - started, tags=tags)

    def _read_timestamp(self, key: str) -> int | None:
        value = self.read_persistent_cache(key)
        return int(value) if value else None

    @staticmethod
    def _seen_at(row: dict[str, Any], source_type: str) -> int:
        field = 'lastMitigated' if source_type == 'patched' else 'lastSeen'
        return int(row.get(field) or row.get('lastSeen') or 0)

    def _remember_submission(self, key: str, submission_token: tuple[str, str]) -> None:
        self._submitted[key] = submission_token
        self._submitted.move_to_end(key)
        if len(self._submitted) > SUBMISSION_CACHE_SIZE:
            self._submitted.popitem(last=False)

    @staticmethod
    def _submission_token(row: dict[str, Any]) -> tuple[str, str]:
        return str(row.get('lastSeen') or ''), str(row.get('hasBeenMitigated') or '0')

    @staticmethod
    def _error_message(error: HTTPClientError) -> str:
        if isinstance(error, HTTPClientSSLError):
            return 'TLS verification failed; configure the Tenable CA with tls_ca_cert.'
        if isinstance(error, HTTPClientStatusError) and error.response is not None:
            if error.response.status_code in (401, 403):
                return (
                    'Authentication failed; verify the API keys and enable Allow API Keys in Tenable Security Center.'
                )
            if error.response.status_code == 400:
                return 'Tenable Security Center rejected the request; verify the API user has repository permissions.'
        return f'Unable to connect to Tenable Security Center: {error}'
