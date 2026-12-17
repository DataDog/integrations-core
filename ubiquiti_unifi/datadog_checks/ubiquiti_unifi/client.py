# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

from datadog_checks.base.utils.http_exceptions import HTTPClientStatusError
from datadog_checks.base.utils.http_protocol import HTTPClient

from .constants import API_KEY_HEADER, API_PREFIX, OPTIONAL_ENDPOINT_STATUS_CODES, STAT_API_PREFIX


def build_root_url(host: str, port: int, base_path: str) -> str:
    formatted_host = f'[{host}]' if ':' in host and not host.startswith('[') else host
    normalized_path = base_path.rstrip('/') if base_path else ''
    return f'https://{formatted_host}:{port}{normalized_path}'


def build_base_url(host: str, port: int, base_path: str) -> str:
    return f'{build_root_url(host, port, base_path)}{API_PREFIX}'


class UnifiClient:
    """Client for the local Ubiquiti UniFi Network Integration API v1 and /stat/* endpoints."""

    def __init__(
        self,
        http: HTTPClient,
        base_url: str,
        api_key: str,
        page_size: int = 200,
        *,
        root_url: str | None = None,
    ) -> None:
        self._http = http
        self._base_url = base_url.rstrip('/')
        if root_url is not None:
            self._root_url = root_url.rstrip('/')
        elif self._base_url.endswith(API_PREFIX):
            self._root_url = self._base_url[: -len(API_PREFIX)]
        else:
            self._root_url = self._base_url
        self._headers = {
            API_KEY_HEADER: api_key,
            'Accept': 'application/json',
        }
        self._page_size = page_size

    def _get_json_url(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        client: HTTPClient | None = None,
    ) -> dict[str, Any]:
        http = client if client is not None else self._http
        response = http.get(url, params=params, headers=self._headers, allow_redirects=False)
        if 300 <= response.status_code < 400:
            location = response.headers.get('location') or response.headers.get('Location') or ''
            safe_location = location.split('?', 1)[0]
            detail = f' to {safe_location}' if safe_location else ''
            raise HTTPClientStatusError(
                f'Unexpected HTTP {response.status_code} redirect from {url}{detail}; '
                'redirects are disabled for authenticated requests',
                response=response,
            )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError(f'Expected JSON object from {url}, got {type(payload).__name__}')
        return payload

    def _get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        client: HTTPClient | None = None,
    ) -> dict[str, Any]:
        return self._get_json_url(f'{self._base_url}{path}', params=params, client=client)

    def _paginate(self, path: str) -> Iterator[dict[str, Any]]:
        offset = 0
        seen_ids: set[str] = set()
        while True:
            payload = self._get_json(path, params={'offset': offset, 'limit': self._page_size})
            raw_items = payload.get('data')
            if not isinstance(raw_items, list):
                break

            page_has_ids = False
            new_id_count = 0
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                item_id = item.get('id')
                if item_id is not None:
                    page_has_ids = True
                    key = str(item_id)
                    if key in seen_ids:
                        continue
                    seen_ids.add(key)
                    new_id_count += 1
                yield item

            count = payload.get('count')
            page_count = count if isinstance(count, int) else len(raw_items)
            total_count = payload.get('totalCount')
            if not raw_items or page_count <= 0:
                break
            if page_has_ids and new_id_count == 0:
                break
            if isinstance(total_count, int) and offset + page_count >= total_count:
                break
            if not isinstance(total_count, int) and page_count < self._page_size:
                break
            offset += page_count

    def _paginate_optional(self, path: str) -> Iterator[dict[str, Any]]:
        try:
            yield from self._paginate(path)
        except HTTPClientStatusError as e:
            if e.response is not None and e.response.status_code in OPTIONAL_ENDPOINT_STATUS_CODES:
                return
            raise

    def get_info(self) -> dict[str, Any]:
        return self._get_json('/info')

    def iter_sites(self) -> Iterator[dict[str, Any]]:
        return self._paginate('/sites')

    def iter_pending_devices(self) -> Iterator[dict[str, Any]]:
        return self._paginate('/pending-devices')

    def iter_devices(self, site_id: str) -> Iterator[dict[str, Any]]:
        return self._paginate(f'/sites/{quote(site_id, safe="")}/devices')

    def get_device_details(self, site_id: str, device_id: str, *, client: HTTPClient | None = None) -> dict[str, Any]:
        return self._get_json(
            f'/sites/{quote(site_id, safe="")}/devices/{quote(device_id, safe="")}',
            client=client,
        )

    def get_device_statistics(
        self, site_id: str, device_id: str, *, client: HTTPClient | None = None
    ) -> dict[str, Any]:
        return self._get_json(
            f'/sites/{quote(site_id, safe="")}/devices/{quote(device_id, safe="")}/statistics/latest',
            client=client,
        )

    def iter_clients(self, site_id: str) -> Iterator[dict[str, Any]]:
        return self._paginate(f'/sites/{quote(site_id, safe="")}/clients')

    def iter_vpn_tunnels(self, site_id: str) -> Iterator[dict[str, Any]]:
        return self._paginate_optional(f'/sites/{quote(site_id, safe="")}/vpn/site-to-site-tunnels')

    def iter_wans(self, site_id: str) -> Iterator[dict[str, Any]]:
        return self._paginate(f'/sites/{quote(site_id, safe="")}/wans')

    def iter_networks(self, site_id: str) -> Iterator[dict[str, Any]]:
        return self._paginate(f'/sites/{quote(site_id, safe="")}/networks')

    def iter_wifi_broadcasts(self, site_id: str) -> Iterator[dict[str, Any]]:
        return self._paginate(f'/sites/{quote(site_id, safe="")}/wifi/broadcasts')

    def get_device_tags(self, site_id: str) -> list[dict[str, Any]]:
        return list(self._paginate(f'/sites/{quote(site_id, safe="")}/device-tags'))

    def _get_stat_list(self, site_ref: str, endpoint: str) -> list[dict[str, Any]]:
        url = f'{self._root_url}{STAT_API_PREFIX}/{quote(site_ref, safe="")}/stat/{endpoint}'
        payload = self._get_json_url(url)
        raw_items = payload.get('data')
        if not isinstance(raw_items, list):
            raise ValueError(f'Expected list in "data" from /stat/{endpoint}, got {type(raw_items).__name__}')
        return [item for item in raw_items if isinstance(item, dict)]

    def get_stat_devices(self, site_ref: str) -> list[dict[str, Any]]:
        return self._get_stat_list(site_ref, 'device')

    def get_stat_health(self, site_ref: str) -> list[dict[str, Any]]:
        return self._get_stat_list(site_ref, 'health')

    def get_stat_sta(self, site_ref: str) -> list[dict[str, Any]]:
        return self._get_stat_list(site_ref, 'sta')
