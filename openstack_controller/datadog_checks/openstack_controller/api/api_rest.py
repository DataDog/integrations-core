# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import re
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

from datadog_checks.openstack_controller.api.api import Api
from datadog_checks.openstack_controller.api.catalog import Catalog
from datadog_checks.openstack_controller.components.component import Component

Microversion = tuple[int, int]
MicroversionService = Literal['compute', 'baremetal', 'volume']
MICROVERSION_ENDPOINT_TYPES = {
    'compute': Component.Types.COMPUTE.value,
    'baremetal': Component.Types.BAREMETAL.value,
    'volume': Component.Types.BLOCK_STORAGE.value,
}

# Highest microversion openstacksdk 4.18 requests for each resource (its `_max_microversion`). Instances configured with
# `openstack_config_file_path` went through openstacksdk, which sent this value capped by the server's maximum on each
# request, overriding any `<service>_microversion` option, so they keep doing so. Resources missing here, such as
# compute limits, were requested with the configured microversion only.
OPENSTACKSDK_MICROVERSIONS: dict[MicroversionService, dict[str, Microversion]] = {
    'compute': {
        'servers': (2, 100),
        'server_diagnostics': (2, 48),
        'hypervisors': (2, 88),
        'quota_sets': (2, 56),
        'services': (2, 69),
        'flavors': (2, 61),
        'aggregates': (2, 81),
    },
    'baremetal': {
        'nodes': (1, 109),
        'portgroups': (1, 26),
        'ports': (1, 101),
        'conductors': (1, 49),
        'volume_connectors': (1, 32),
        'volume_targets': (1, 32),
        'drivers': (1, 86),
        'allocations': (1, 60),
    },
    'volume': {
        'volumes': (3, 71),
        'snapshots': (3, 65),
        'transfers': (3, 55),
        'clusters': (3, 26),
    },
}


def parse_microversion(version: Any) -> Microversion | None:
    try:
        major, minor = version.split('.')
        return int(major), int(minor)
    except (AttributeError, ValueError):
        return None


def format_microversion(version: Microversion) -> str:
    return f'{version[0]}.{version[1]}'


def service_version(document: Any, service: MicroversionService) -> dict[str, Any]:
    if not isinstance(document, dict):
        return {}
    # Nova answers with `version`, Ironic with `default_version`, Cinder with a `versions` list.
    version = document.get('version') or document.get('default_version')
    if isinstance(version, dict):
        return version
    versions = document.get('versions')
    if not isinstance(versions, list):
        return {}
    candidates = [entry for entry in versions if isinstance(entry, dict)]
    if service == 'volume':
        candidates = [entry for entry in candidates if str(entry.get('id', '')).split('.', 1)[0] == 'v3']
    return next(
        (entry for entry in candidates if entry.get('status') == 'CURRENT'), candidates[0] if candidates else {}
    )


class ApiRest(Api):
    def __init__(self, config, logger, http):
        super(ApiRest, self).__init__()
        self.log = logger
        self.config = config
        self.http = http
        self._add_microversion_headers()

        self._interface = self.config.endpoint_interface if self.config.endpoint_interface else 'public'
        self._region_id = self.config.endpoint_region_id
        self._catalog = None
        self._current_project_id = None
        self._service_versions: dict[tuple[MicroversionService, str], dict[str, Any]] = {}

    def auth_url(self):
        return self.config.auth_url

    def component_in_catalog(self, component_types):
        return self._catalog.has_component(component_types)

    def get_response_time(self, endpoint_types, remove_project_id=True, is_heat=False):
        endpoint = (
            self._catalog.get_endpoint_by_type(endpoint_types).replace(f"/v1/{self._current_project_id}", "")
            if is_heat
            else (
                self._catalog.get_endpoint_by_type(endpoint_types).replace(self._current_project_id, "")
                if self._current_project_id and remove_project_id
                else self._catalog.get_endpoint_by_type(endpoint_types)
            )
        )
        self.log.debug("getting response time for `%s`", endpoint)
        response = self.http.get(endpoint)
        response.raise_for_status()
        return response.elapsed.total_seconds() * 1000

    def get_auth_projects(self):
        response = self.http.get('{}/v3/auth/projects'.format(self.config.keystone_server_url))
        response.raise_for_status()
        return response.json().get('projects', [])

    def authorize_user(self):
        data = {
            "auth": {
                "identity": {
                    "methods": ["password"],
                    "password": {
                        "user": {
                            "name": self.config.username,
                            "password": self.config.password,
                            "domain": self.config.user_domain,
                        }
                    },
                },
            }
        }
        # Testing purposes (we need this header to redirect requests correctly with caddy)
        self.http.options['headers']['X-Auth-Type'] = "unscoped"
        self._authorize_data(data)
        self._current_project_id = None
        # Each check run starts here; discover versions again in case the cloud was upgraded.
        self._service_versions.clear()

    def authorize_system(self):
        data = {
            "auth": {
                "identity": {
                    "methods": ["password"],
                    "password": {
                        "user": {
                            "name": self.config.username,
                            "password": self.config.password,
                            "domain": self.config.user_domain,
                        }
                    },
                },
                "scope": {"system": {"all": True}},
            }
        }
        # Testing purposes (we need this header to redirect requests correctly with caddy)
        self.http.options['headers']['X-Auth-Type'] = "system"
        self._authorize_data(data)
        self._current_project_id = None

    def authorize_project(self, project_id):
        data = {
            "auth": {
                "identity": {
                    "methods": ["password"],
                    "password": {
                        "user": {
                            "name": self.config.username,
                            "password": self.config.password,
                            "domain": self.config.user_domain,
                        }
                    },
                },
                "scope": {"project": {"id": project_id}},
            }
        }
        # Testing purposes (we need this header to redirect requests correctly with caddy)
        self.http.options['headers']['X-Auth-Type'] = project_id
        self._authorize_data(data)
        self._current_project_id = project_id

    def _authorize_data(self, data):
        self.log.debug("creating auth token")
        response = self.http.post('{}/v3/auth/tokens'.format(self.config.keystone_server_url), json=data)
        response.raise_for_status()
        response_json = response.json()
        self._catalog = Catalog(
            response_json.get('token', {}).get('catalog', []),
            self._interface,
            self._region_id,
        )
        self.http.options['headers']['X-Auth-Token'] = response.headers['X-Subject-Token']

    def _add_microversion_headers(self):
        if self.config.nova_microversion:
            self.log.debug("adding X-OpenStack-Nova-API-Version header to `%s`", self.config.nova_microversion)
            self.http.options['headers']['X-OpenStack-Nova-API-Version'] = self.config.nova_microversion

        if self.config.ironic_microversion:
            self.log.debug("adding X-OpenStack-Ironic-API-Version header to `%s`", self.config.ironic_microversion)
            self.http.options['headers']['X-OpenStack-Ironic-API-Version'] = self.config.ironic_microversion

        if self.config.cinder_microversion:
            self.log.debug("adding OpenStack-API-Version header to `%s`", self.config.cinder_microversion)
            self.http.options['headers']['OpenStack-API-Version'] = self.config.cinder_microversion

    def _microversion_headers(self, service: MicroversionService, resource: str) -> dict[str, str] | None:
        """Headers requesting `resource` at the microversion openstacksdk would have used, or None."""
        sdk_max = OPENSTACKSDK_MICROVERSIONS[service].get(resource)
        if not self.config.negotiate_microversions or sdk_max is None:
            return None
        version_data = self._service_version(service)
        server_min = parse_microversion(version_data.get('min_version'))
        server_max = parse_microversion(version_data.get('version'))
        if server_min is None or server_max is None:
            return None
        version = min(sdk_max, server_max)
        if version < server_min:
            return None
        version = format_microversion(version)
        headers = {'OpenStack-API-Version': f'{service} {version}'}
        if service == 'compute':
            headers['X-OpenStack-Nova-API-Version'] = version
        elif service == 'baremetal':
            headers['X-OpenStack-Ironic-API-Version'] = version
        return headers

    def _discovery_endpoint(self, endpoint: str) -> str:
        # Cinder and some Nova catalogs append the project ID to a shared discovery URL.
        if self._current_project_id:
            url = urlsplit(endpoint)
            path = url.path.rstrip('/')
            if path.endswith(f'/{self._current_project_id}'):
                return urlunsplit(
                    (url.scheme, url.netloc, path.removesuffix(self._current_project_id), url.query, url.fragment)
                )
        return endpoint

    def _service_version(self, service: MicroversionService) -> dict[str, Any]:
        endpoint = self._discovery_endpoint(self._catalog.get_endpoint_by_type(MICROVERSION_ENDPOINT_TYPES[service]))
        key = (service, endpoint.rstrip('/'))
        if key not in self._service_versions:
            try:
                response = self.http.get(endpoint)
                response.raise_for_status()
                self._service_versions[key] = service_version(response.json(), service)
            except (requests.exceptions.RequestException, ValueError) as e:
                # Without a microversion the server answers at its minimum, changing the emitted tags and metrics.
                self.log.warning(
                    "Cannot read the %s version document at `%s`, sending no microversion: %s", service, endpoint, e
                )
                self._service_versions[key] = {}
        return self._service_versions[key]

    def _versioned_endpoint(self, service: Literal['compute', 'volume']) -> str:
        endpoint = self._catalog.get_endpoint_by_type(MICROVERSION_ENDPOINT_TYPES[service])
        if not self.config.openstack_config_file_path:
            return endpoint
        source = urlsplit(endpoint)
        if any(re.fullmatch(r'v[0-9]+(?:\.[0-9]+)?', part) for part in source.path.split('/')):
            return endpoint

        discovery_endpoint = self._discovery_endpoint(endpoint).rstrip('/')
        project_suffix = source.path.rstrip('/').removeprefix(urlsplit(discovery_endpoint).path.rstrip('/'))
        version = self._service_version(service)
        suffix = '/v2.1' if service == 'compute' else '/v3'
        version_id = version.get('id')
        if service == 'volume':
            version_id = str(version_id).split('.', 1)[0]
        links = version.get('links')
        if not isinstance(links, list) or version_id != suffix[1:]:
            return endpoint
        for link in links:
            if not isinstance(link, dict) or link.get('rel') != 'self':
                continue
            href = link.get('href')
            if not isinstance(href, str) or '\\' in href or any(ord(char) <= 32 or ord(char) == 127 for char in href):
                continue
            try:
                target = urlsplit(urljoin(discovery_endpoint + '/', href))
                default_port = 443 if source.scheme == 'https' else 80
                if (
                    source.scheme in ('http', 'https')
                    and target.scheme == source.scheme
                    and target.hostname == source.hostname
                    and (target.port if target.port is not None else default_port)
                    == (source.port if source.port is not None else default_port)
                    and source.username is None
                    and target.username is None
                    and not target.query
                    and not target.fragment
                    and target.path.rstrip('/').endswith(suffix)
                ):
                    # Only take the path from discovery; keep the catalog authority and project scope.
                    path = target.path.rstrip('/') + project_suffix
                    return urlunsplit((source.scheme, source.netloc, path, '', ''))
            except ValueError:
                continue
        return endpoint

    def _versionless_catalog_endpoint(self, service_types: list[str], suffix: str) -> str:
        endpoint = self._catalog.get_endpoint_by_type(service_types)
        if not self.config.openstack_config_file_path:
            return endpoint
        url = urlsplit(endpoint)
        path = url.path.rstrip('/')
        if not path.endswith(suffix):
            return endpoint
        return urlunsplit((url.scheme, url.netloc, path.removesuffix(suffix), url.query, url.fragment))

    def _identity_endpoint(self) -> str:
        # Catalogs often register Keystone with its `/v3` suffix, which the identity request paths already include.
        return self._catalog.get_endpoint_by_type(Component.Types.IDENTITY.value).rstrip('/').removesuffix('/v3')

    def get_identity_regions(self):
        response = self.http.get('{}/v3/regions'.format(self._identity_endpoint()))
        response.raise_for_status()
        return response.json().get('regions', [])

    def get_identity_domains(self):
        response = self.http.get('{}/v3/domains'.format(self._identity_endpoint()))
        response.raise_for_status()
        return response.json().get('domains', [])

    def get_identity_projects(self):
        response = self.http.get('{}/v3/projects'.format(self._identity_endpoint()))
        response.raise_for_status()
        return response.json().get('projects', [])

    def get_identity_users(self):
        response = self.http.get('{}/v3/users'.format(self._identity_endpoint()))
        response.raise_for_status()
        return response.json().get('users', [])

    def get_identity_groups(self):
        response = self.http.get('{}/v3/groups'.format(self._identity_endpoint()))
        response.raise_for_status()
        return response.json().get('groups', [])

    def get_identity_group_users(self, group_id):
        response = self.http.get('{}/v3/groups/{}/users'.format(self._identity_endpoint(), group_id))
        response.raise_for_status()
        return response.json().get('users', [])

    def get_identity_services(self):
        response = self.http.get('{}/v3/services'.format(self._identity_endpoint()))
        response.raise_for_status()
        return response.json().get('services', [])

    def get_identity_registered_limits(self):
        response = self.http.get('{}/v3/registered_limits'.format(self._identity_endpoint()))
        response.raise_for_status()
        return response.json().get('registered_limits', [])

    def get_identity_limits(self):
        response = self.http.get('{}/v3/limits'.format(self._identity_endpoint()))
        response.raise_for_status()
        return response.json().get('limits', [])

    def get_block_storage_volumes(self, project_id):
        return self.make_paginated_request(
            f"{self._versioned_endpoint('volume')}/volumes/detail",
            'volumes',
            'id',
            next_signifier='volumes_links',
            extra_headers=self._microversion_headers('volume', 'volumes'),
        )

    def get_block_storage_transfers(self, project_id):
        response = self.http.get(
            f"{self._versioned_endpoint('volume')}/os-volume-transfer/detail",
            extra_headers=self._microversion_headers('volume', 'transfers'),
        )
        response.raise_for_status()
        return response.json().get('transfers', {})

    def get_block_storage_snapshots(self, project_id):
        return self.make_paginated_request(
            f"{self._versioned_endpoint('volume')}/snapshots/detail",
            'snapshots',
            'id',
            next_signifier='snapshots_links',
            extra_headers=self._microversion_headers('volume', 'snapshots'),
        )

    def get_block_storage_pools(self, project_id):
        response = self.http.get(f"{self._versioned_endpoint('volume')}/scheduler-stats/get_pools")
        response.raise_for_status()
        return response.json().get('pools', {})

    def get_block_storage_clusters(self, project_id):
        response = self.http.get(
            f"{self._versioned_endpoint('volume')}/clusters/detail",
            extra_headers=self._microversion_headers('volume', 'clusters'),
        )
        response.raise_for_status()
        return response.json().get('clusters', {})

    def get_compute_limits(self, project_id):
        params = {'tenant_id': project_id}
        response = self.http.get(f"{self._versioned_endpoint('compute')}/limits", params=params)
        response.raise_for_status()
        return response.json().get('limits', {})

    def get_compute_aggregates(self):
        response = self.http.get(
            f"{self._versioned_endpoint('compute')}/os-aggregates",
            extra_headers=self._microversion_headers('compute', 'aggregates'),
        )
        response.raise_for_status()
        return response.json().get('aggregates', [])

    def get_compute_quota_sets(self, project_id):
        response = self.http.get(
            f"{self._versioned_endpoint('compute')}/os-quota-sets/{project_id}",
            extra_headers=self._microversion_headers('compute', 'quota_sets'),
        )
        response.raise_for_status()
        return response.json().get('quota_set', {})

    def get_compute_all_servers(self):
        params = {'all_tenants': True}
        return self.make_paginated_request(
            f"{self._versioned_endpoint('compute')}/servers/detail",
            'servers',
            'id',
            next_signifier='servers_links',
            params=params,
            extra_headers=self._microversion_headers('compute', 'servers'),
        )

    def get_compute_servers(self, project_id):
        params = {'project_id': project_id}
        return self.make_paginated_request(
            f"{self._versioned_endpoint('compute')}/servers/detail",
            'servers',
            'id',
            next_signifier='servers_links',
            params=params,
            extra_headers=self._microversion_headers('compute', 'servers'),
        )

    def get_compute_server_diagnostics(self, server_id):
        response = self.http.get(
            f"{self._versioned_endpoint('compute')}/servers/{server_id}/diagnostics",
            extra_headers=self._microversion_headers('compute', 'server_diagnostics'),
        )
        response.raise_for_status()
        return response.json()

    def get_compute_flavor(self, flavor_id):
        response = self.http.get(
            f"{self._versioned_endpoint('compute')}/flavors/{flavor_id}",
            extra_headers=self._microversion_headers('compute', 'flavors'),
        )
        response.raise_for_status()
        return response.json().get('flavor', {})

    def get_compute_services(self):
        response = self.http.get(
            f"{self._versioned_endpoint('compute')}/os-services",
            extra_headers=self._microversion_headers('compute', 'services'),
        )
        response.raise_for_status()
        return response.json().get('services', [])

    def get_compute_flavors(self):
        return self.make_paginated_request(
            f"{self._versioned_endpoint('compute')}/flavors/detail",
            'flavors',
            'id',
            next_signifier='flavors_links',
            extra_headers=self._microversion_headers('compute', 'flavors'),
            use_configured_limit=False,
        )

    def get_compute_hypervisors(self):
        return self.make_paginated_request(
            f"{self._versioned_endpoint('compute')}/os-hypervisors/detail",
            'hypervisors',
            'id',
            next_signifier='hypervisors_links',
            extra_headers=self._microversion_headers('compute', 'hypervisors'),
            use_configured_limit=False,
        )

    def get_compute_hypervisor_uptime(self, hypervisor_id):
        response = self.http.get(f"{self._versioned_endpoint('compute')}/os-hypervisors/{hypervisor_id}/uptime")
        response.raise_for_status()
        return response.json().get('hypervisor', {})

    def get_network_agents(self):
        response = self.http.get(
            '{}/v2.0/agents'.format(self._catalog.get_endpoint_by_type(Component.Types.NETWORK.value))
        )
        response.raise_for_status()
        return response.json().get('agents', [])

    def get_network_networks(self, project_id):
        params = {'project_id': project_id}
        return self.make_paginated_request(
            '{}/v2.0/networks'.format(self._catalog.get_endpoint_by_type(Component.Types.NETWORK.value)),
            'networks',
            'id',
            next_signifier='networks_links',
            params=params,
        )

    def get_network_quota(self, project_id):
        response = self.http.get(
            '{}/v2.0/quotas/{}'.format(self._catalog.get_endpoint_by_type(Component.Types.NETWORK.value), project_id)
        )
        response.raise_for_status()
        return response.json().get('quota', [])

    def make_paginated_request(
        self,
        url,
        resource_name,
        marker_name,
        next_signifier='next',
        params=None,
        extra_headers=None,
        *,
        use_configured_limit: bool = True,
    ):
        def make_request(url, params):
            resp = self.http.get(url, params=params, extra_headers=extra_headers)
            resp.raise_for_status()
            response_json = resp.json()
            return response_json

        marker = None
        item_list = []
        params = {} if params is None else params

        limit = self.config.paginated_limit if use_configured_limit else None
        if limit is not None:
            params['limit'] = limit
        elif not self.config.openstack_config_file_path:
            # Direct config reads one page unless the endpoint honors the configured limit.
            response_json = make_request(url, params)
            return response_json if resource_name is None else response_json.get(resource_name, [])
        while True:
            self.log.debug(
                "making paginated request [limit=%s, marker=%s]",
                limit,
                marker,
            )
            if marker is not None:
                params['marker'] = marker

            response_json = make_request(url, params)
            resources = response_json if resource_name is None else response_json.get(resource_name, [])
            if len(resources) > 0:
                last_item = resources[-1]
                if marker is not None and last_item.get(marker_name) == marker:
                    # The server ignored `marker` and returned the same page again; stop instead of looping forever.
                    self.log.warning("Stopping pagination of `%s`: the server ignored marker `%s`", url, marker)
                    break
                item_list.extend(resources)

                if next_signifier == f'{resource_name}_links':
                    has_next_link = False
                    links = response_json.get(next_signifier, [])
                    for link in links:
                        link_type = link.get('rel')
                        if link_type == 'next':
                            has_next_link = True
                            break
                    if not has_next_link:
                        break
                else:
                    next_item = (
                        response_json[-1].get(next_signifier)
                        if resource_name is None
                        else response_json.get(next_signifier)
                    )
                    if next_item is None:
                        break

                marker = last_item.get(marker_name)
            else:
                break

            if marker is None:
                break

        return item_list

    def get_baremetal_nodes(self):
        def use_legacy_nodes_resource(microversion):
            self.log.debug("Configured ironic microversion: %s", microversion)
            if not microversion:
                return True
            legacy_microversion = True
            try:
                legacy_microversion = float(microversion) < 1.43
            except Exception as e:
                if microversion.lower() == 'latest':
                    legacy_microversion = False
                else:
                    raise Exception(f"Invalid ironic microversion, cannot collect baremetal nodes: {str(e)}")
            self.log.debug("Collecting baremetal nodes with use_legacy_nodes_resource =%s", legacy_microversion)
            return legacy_microversion

        ironic_endpoint = self._versionless_catalog_endpoint(Component.Types.BAREMETAL.value, '/v1')

        params = {}
        if use_legacy_nodes_resource(self.config.ironic_microversion):
            url = '{}/v1/nodes/detail'.format(ironic_endpoint)
        else:
            params = {'detail': True}
            url = '{}/v1/nodes'.format(ironic_endpoint)

        nodes = self.make_paginated_request(
            url, 'nodes', 'uuid', params=params, extra_headers=self._microversion_headers('baremetal', 'nodes')
        )
        if self.config.negotiate_microversions:
            for node in nodes:
                # Before microversion 1.2, Ironic reports the `available` provision state as null; openstacksdk
                # reported it as `available`, which `openstack_config_file_path` instances keep.
                if node.get('provision_state') is None:
                    node['provision_state'] = 'available'
        return nodes

    def get_baremetal_portgroups(self, node_id):
        return self.make_paginated_request(
            '{}/v1/nodes/{}/portgroups/detail'.format(
                self._versionless_catalog_endpoint(Component.Types.BAREMETAL.value, '/v1'), node_id
            ),
            'portgroups',
            'uuid',
            extra_headers=self._microversion_headers('baremetal', 'portgroups'),
        )

    def get_baremetal_ports(self):
        return self.make_paginated_request(
            '{}/v1/ports/detail'.format(self._versionless_catalog_endpoint(Component.Types.BAREMETAL.value, '/v1')),
            'ports',
            'uuid',
            extra_headers=self._microversion_headers('baremetal', 'ports'),
        )

    def get_baremetal_conductors(self):
        ironic_endpoint = self._versionless_catalog_endpoint(Component.Types.BAREMETAL.value, '/v1')

        url = '{}/v1/conductors'.format(ironic_endpoint)

        return self.make_paginated_request(
            url,
            'conductors',
            'hostname',
            params={},
            extra_headers=self._microversion_headers('baremetal', 'conductors'),
        )

    def get_baremetal_volume_connectors(self):
        return self.make_paginated_request(
            '{}/v1/volume/connectors'.format(
                self._versionless_catalog_endpoint(Component.Types.BAREMETAL.value, '/v1')
            ),
            'connectors',
            'uuid',
            extra_headers=self._microversion_headers('baremetal', 'volume_connectors'),
        )

    def get_baremetal_volume_targets(self):
        return self.make_paginated_request(
            '{}/v1/volume/targets'.format(self._versionless_catalog_endpoint(Component.Types.BAREMETAL.value, '/v1')),
            'targets',
            'uuid',
            extra_headers=self._microversion_headers('baremetal', 'volume_targets'),
        )

    def get_baremetal_drivers(self):
        response = self.http.get(
            '{}/v1/drivers'.format(self._versionless_catalog_endpoint(Component.Types.BAREMETAL.value, '/v1')),
            extra_headers=self._microversion_headers('baremetal', 'drivers'),
        )
        response.raise_for_status()
        return response.json().get('drivers', [])

    def get_baremetal_allocations(self):
        return self.make_paginated_request(
            '{}/v1/allocations'.format(self._versionless_catalog_endpoint(Component.Types.BAREMETAL.value, '/v1')),
            'allocations',
            'uuid',
            extra_headers=self._microversion_headers('baremetal', 'allocations'),
        )

    def get_load_balancer_loadbalancers(self, project_id):
        params = {'project_id': project_id}
        return self.make_paginated_request(
            '{}/v2/lbaas/loadbalancers'.format(self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value)),
            'loadbalancers',
            'id',
            next_signifier='loadbalancers_links',
            params=params,
        )

    def get_load_balancer_loadbalancer_stats(self, loadbalancer_id):
        response = self.http.get(
            '{}/v2/lbaas/loadbalancers/{}/stats'.format(
                self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value), loadbalancer_id
            )
        )
        response.raise_for_status()
        return response.json().get('stats', {})

    def get_load_balancer_listeners(self, project_id):
        params = {'project_id': project_id}
        return self.make_paginated_request(
            '{}/v2/lbaas/listeners'.format(self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value)),
            'listeners',
            'id',
            next_signifier='listeners_links',
            params=params,
        )

    def get_load_balancer_listener_stats(self, listener_id):
        response = self.http.get(
            '{}/v2/lbaas/listeners/{}/stats'.format(
                self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value), listener_id
            )
        )
        response.raise_for_status()
        return response.json().get('stats', {})

    def get_load_balancer_pools(self, project_id):
        params = {'project_id': project_id}
        return self.make_paginated_request(
            '{}/v2/lbaas/pools'.format(self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value)),
            'pools',
            'id',
            next_signifier='pools_links',
            params=params,
        )

    def get_load_balancer_pool_members(self, pool_id, project_id):
        params = {'project_id': project_id}
        return self.make_paginated_request(
            '{}/v2/lbaas/pools/{}/members'.format(
                self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value), pool_id
            ),
            'members',
            'id',
            next_signifier='members_links',
            params=params,
            use_configured_limit=False,
        )

    def get_load_balancer_healthmonitors(self, project_id):
        params = {'project_id': project_id}
        return self.make_paginated_request(
            '{}/v2/lbaas/healthmonitors'.format(
                self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value)
            ),
            'healthmonitors',
            'id',
            next_signifier='healthmonitors_links',
            params=params,
            use_configured_limit=False,
        )

    def get_load_balancer_quotas(self, project_id):
        params = {'project_id': project_id}
        response = self.http.get(
            '{}/v2/lbaas/quotas'.format(self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value)),
            params=params,
        )
        response.raise_for_status()
        return response.json().get('quotas', [])

    def get_load_balancer_amphorae(self, project_id):
        params = {'project_id': project_id}
        return self.make_paginated_request(
            '{}/v2/octavia/amphorae'.format(self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value)),
            'amphorae',
            'id',
            next_signifier='amphorae_links',
            params=params,
        )

    def get_load_balancer_amphora_stats(self, amphora_id):
        response = self.http.get(
            '{}/v2/octavia/amphorae/{}/stats'.format(
                self._catalog.get_endpoint_by_type(Component.Types.LOAD_BALANCER.value), amphora_id
            )
        )
        response.raise_for_status()
        return response.json().get('amphora_stats', [])

    def get_glance_images(self):
        return self.make_paginated_request(
            '{}/v2/images'.format(self._versionless_catalog_endpoint(Component.Types.IMAGE.value, '/v2')),
            'images',
            'id',
            next_signifier='next',
        )

    def get_glance_members(self, image_id):
        response = self.http.get(
            '{}/v2/images/{}/members'.format(
                self._versionless_catalog_endpoint(Component.Types.IMAGE.value, '/v2'), image_id
            )
        )
        response.raise_for_status()
        return response.json().get('members', [])

    def get_heat_stacks(self, project_id):
        return self.make_paginated_request(
            '{}/stacks'.format(self._catalog.get_endpoint_by_type(Component.Types.HEAT.value)),
            'stacks',
            'id',
            next_signifier='links',
        )

    def get_swift_containers(self, account_id):
        params = {'format': 'json'}
        return self.make_paginated_request(
            '{}'.format(self._catalog.get_endpoint_by_type(Component.Types.SWIFT.value)),
            None,
            'name',
            next_signifier='name',
            params=params,
        )
