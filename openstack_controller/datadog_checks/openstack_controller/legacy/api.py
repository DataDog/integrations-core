# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import copy
from collections.abc import Iterator
from logging import Logger
from os import environ
from time import sleep
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlsplit, urlunsplit

from keystoneauth1 import discover
from keystoneauth1.adapter import Adapter
from openstack import connection, utils
from openstack.exceptions import SDKException

from datadog_checks.base.utils.http_exceptions import (
    HTTPClientConnectionError,
    HTTPClientSSLError,
    HTTPClientStatusError,
    HTTPClientTimeoutError,
)
from datadog_checks.base.utils.http_protocol import HTTPClient, HTTPResponse

from .exceptions import (
    AuthenticationNeeded,
    IncompleteIdentity,
    InstancePowerOffFailure,
    KeystoneUnreachable,
    MissingNeutronEndpoint,
    MissingNovaEndpoint,
    RetryLimitExceeded,
)
from .settings import (
    DEFAULT_KEYSTONE_API_VERSION,
    DEFAULT_MAX_RETRY,
    DEFAULT_NEUTRON_API_VERSION,
    DEFAULT_PAGINATED_LIMIT,
)

UNSCOPED_AUTH = 'unscoped'
NAMED_CLOUD_REDIRECT_LIMIT = 30
NAMED_CLOUD_RETRY_STATUSES = (429, 503)


def _retry_delays(fixed_delay: float | None) -> Iterator[float]:
    # Match Keystoneauth's default backoff when the adapter does not specify a fixed delay.
    delay = fixed_delay or 0.5
    while True:
        yield delay
        if not fixed_delay:
            delay = min(delay * 2, 60)


class ApiFactory(object):
    @staticmethod
    def create(logger, instance_config, requests_wrapper):
        paginated_limit = instance_config.get('paginated_limit', DEFAULT_PAGINATED_LIMIT)
        user = instance_config.get("user")
        openstack_config_file_path = instance_config.get("openstack_config_file_path")
        openstack_cloud_name = instance_config.get("openstack_cloud_name")

        # If an OpenStack configuration is specified, an OpenstackSDKApi is created, and the authentication
        # is made directly from the OpenStack configuration file
        if openstack_cloud_name is None:
            keystone_server_url = instance_config.get("keystone_server_url")
            api = SimpleApi(logger, keystone_server_url, requests_wrapper, limit=paginated_limit)
            api.connect(user)
        else:
            api = OpenstackSDKApi(logger, requests_wrapper)
            api.connect(openstack_config_file_path, openstack_cloud_name)

        return api


class AbstractApi(object):
    def __init__(self, logger):
        self.logger = logger

    def get_keystone_endpoint(self):
        raise NotImplementedError()

    def get_nova_endpoint(self):
        raise NotImplementedError()

    def get_neutron_endpoint(self):
        raise NotImplementedError()

    def get_projects(self):
        raise NotImplementedError()

    def get_os_hypervisor_uptime(self, hypervisor):
        raise NotImplementedError()

    def get_os_aggregates(self):
        raise NotImplementedError()

    def get_os_hypervisors_detail(self):
        raise NotImplementedError()

    def get_servers_detail(self, query_params):
        raise NotImplementedError()

    def get_flavors_detail(self, query_params):
        raise NotImplementedError()

    def get_server_diagnostics(self, server_id):
        raise NotImplementedError()

    def get_project_limits(self, project_id):
        raise NotImplementedError()

    def get_networks(self):
        raise NotImplementedError()


class OpenstackSDKApi(AbstractApi):
    def __init__(self, logger: Logger, http: HTTPClient):
        super(OpenstackSDKApi, self).__init__(logger)
        self.http = http
        self.connection: connection.Connection | None = None
        self.services = {}
        self.endpoints = {}
        self.projects = None

    def connect(self, openstack_sdk_config_file_path, openstack_sdk_cloud_name):
        if openstack_sdk_config_file_path is not None:
            # Set the environment variable to the path of the config file for openstacksdk to find it
            environ["OS_CLIENT_CONFIG_FILE"] = openstack_sdk_config_file_path
        self.connection = connection.Connection(cloud=openstack_sdk_cloud_name)
        # Raise error if the connection failed
        self.connection.authorize()

    def _get_connection(self) -> connection.Connection:
        if self.connection is None:
            raise AuthenticationNeeded()
        return self.connection

    def _get_service(self, service_name):
        if service_name not in self.services:
            self.services[service_name] = self._get_connection().get_service(service_name)
        return self.services[service_name]

    def _get_endpoint(self, service_name):
        sdk = self._get_connection()

        if service_name not in self.endpoints:
            try:
                service_filter = {'service_id': self._get_service(service_name)['id']}
                endpoints_list = sdk.search_endpoints(filters=service_filter)

                if not endpoints_list:
                    return None

                self.endpoints[service_name] = None
                # Get the public or the internal endpoint
                for endpoint in endpoints_list:
                    if endpoint['interface'] == 'public':
                        self.endpoints[service_name] = endpoint
                        return self.endpoints[service_name]
                    elif endpoint['interface'] == 'internal':
                        self.endpoints[service_name] = endpoint
            except Exception as e:
                self.logger.debug("Error contacting openstack endpoint with openstacksdk: %s", e)

        return self.endpoints[service_name]

    def get_keystone_endpoint(self):
        keystone_endpoint = self._get_endpoint('keystone')

        if keystone_endpoint is None:
            raise KeystoneUnreachable()
        return keystone_endpoint['links']['self']

    def get_nova_endpoint(self):
        nova_endpoint = self._get_endpoint('nova')

        if nova_endpoint is None:
            raise MissingNovaEndpoint()
        return nova_endpoint['links']['self']

    def get_neutron_endpoint(self):
        neutron_endpoint = self._get_endpoint('neutron')

        if neutron_endpoint is None:
            raise MissingNeutronEndpoint()
        return neutron_endpoint['links']['self']

    def get_projects(self):
        sdk = self._get_connection()
        if self.projects is None:
            self.projects = sdk.search_projects()
        return self.projects

    @staticmethod
    def _data_url(proxy: Adapter, path: str) -> str:
        # Use the same proxy as the SDK resource methods, not the Keystone endpoint records used for API health checks.
        endpoint = proxy.get_endpoint()
        if not endpoint:
            raise SDKException(f'No endpoint found for {proxy.service_type}')
        # The SDK expands these overrides when it builds a resource request, not in Adapter.get_endpoint().
        if proxy.endpoint_override:
            for field, get_id in (('project_id', proxy.get_project_id), ('user_id', proxy.get_user_id)):
                placeholder = f'%({field})s'
                if placeholder in endpoint:
                    value = get_id()
                    if not value:
                        raise ValueError(f'The authenticated scope does not provide {field} for the endpoint override')
                    endpoint = endpoint.replace(placeholder, value)
        return f'{endpoint.rstrip("/")}/{path}'

    @staticmethod
    def _microversion(proxy: Adapter, maximum: str | None = None) -> str | None:
        return proxy.default_microversion or utils.maximum_supported_microversion(proxy, maximum)

    @staticmethod
    def _same_origin_redirect(url: str, location: str) -> str | None:
        source = urlsplit(url)
        try:
            target = urlsplit(urljoin(url, location))
            default_port = {'https': 443, 'http': 80}.get(source.scheme)
            if (
                target.scheme != source.scheme
                or target.hostname != source.hostname
                or (target.port if target.port is not None else default_port)
                != (source.port if source.port is not None else default_port)
                or target.username is not None
            ):
                return None
        except ValueError:
            return None
        # Use the selected authority in the request rather than trusting the spelling from Location.
        return urlunsplit((source.scheme, source.netloc, target.path, target.query, ''))

    def _request(
        self,
        proxy: Adapter,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        microversion: str | None = None,
    ) -> HTTPResponse:
        session = proxy.session
        verify = session.verify
        if verify is True or verify is None:
            # A managed TLS context needs the CA path before Requests merges environment settings.
            verify = environ.get('REQUESTS_CA_BUNDLE') or environ.get('CURL_CA_BUNDLE') or verify
        headers = {'Accept': 'application/json', **proxy.additional_headers}
        if microversion:
            headers['OpenStack-API-Version'] = f'{proxy.service_type} {microversion}'
            if proxy.service_type == 'compute':
                headers['X-OpenStack-Nova-API-Version'] = microversion
        can_renew = True
        redirects_left = NAMED_CLOUD_REDIRECT_LIMIT
        connect_retries = proxy.connect_retries or 0
        status_retries = proxy.status_code_retries or 0
        retry_statuses = proxy.retriable_status_codes or NAMED_CLOUD_RETRY_STATUSES
        connect_delays = _retry_delays(proxy.connect_retry_delay)
        status_delays = _retry_delays(proxy.status_code_retry_delay)
        while True:
            auth_headers = session.get_auth_headers() or {}
            try:
                response = self.http.get(
                    url,
                    params=params,
                    extra_headers={**headers, **auth_headers},
                    verify=verify,
                    cert=session.cert,
                    timeout=session.timeout,
                    allow_redirects=False,
                )
            except (HTTPClientConnectionError, HTTPClientTimeoutError) as e:
                # Keystoneauth retries timeouts and connection failures, but not TLS failures.
                if connect_retries <= 0 or isinstance(e, HTTPClientSSLError):
                    raise
                connect_retries -= 1
                sleep(next(connect_delays))
                continue

            status = response.status_code
            if status == 401 and can_renew and session.invalidate():
                can_renew = False
                response.close()
                continue
            if status >= 400 and status != 401 and status in retry_statuses and status_retries > 0:
                status_retries -= 1
                try:
                    retry_after = int(response.headers.get('Retry-After', ''))
                except ValueError:
                    retry_after = -1
                response.close()
                sleep(retry_after if retry_after >= 0 else next(status_delays))
                connect_delays = _retry_delays(proxy.connect_retry_delay)
                continue
            if not 300 <= status < 400:
                response.raise_for_status()
                return response

            location = response.headers.get('Location')
            next_url = (
                self._same_origin_redirect(url, location) if location and status in (301, 302, 303, 307, 308) else None
            )
            response.close()
            if next_url is None or not redirects_left:
                raise HTTPClientStatusError(
                    f'Unexpected redirect from OpenStack data endpoint (HTTP {status})', response
                )
            redirects_left -= 1
            connect_delays = _retry_delays(proxy.connect_retry_delay)
            status_delays = _retry_delays(proxy.status_code_retry_delay)
            # The Location supplies its own query, just as it does for SDK redirects.
            url, params = next_url, None

    def _get_collection(
        self,
        proxy: Adapter,
        path: str,
        key: str,
        *,
        params: dict[str, Any] | None = None,
        max_microversion: str | None = None,
    ) -> list[dict[str, Any]]:
        url = self._data_url(proxy, path)
        version = self._microversion(proxy, max_microversion)
        filters = {name: value for name, value in (params or {}).items() if name not in ('limit', 'marker')}
        query = params or {}
        items = []
        seen_links: set[str] = set()
        seen_markers = {str(query['marker'])} if 'marker' in query else set()
        while True:
            response = self._request(proxy, url, params=query, microversion=version)
            payload = response.json()
            page = payload.get(key, [])
            items.extend(page)
            if not page:
                return items

            links = payload.get('links', payload.get(f'{key}_links')) or []
            next_link = next((link['href'] for link in links if link.get('rel') == 'next' and 'href' in link), None)
            next_link = next_link or payload.get('next') or response.links.get('next', {}).get('url')
            if not next_link:
                return items
            # Nova and Neutron page the same collection by query. Keep the SDK-selected URL even if the link
            # advertises a public hostname or a different path prefix.
            next_params = parse_qs(urlsplit(next_link).query, keep_blank_values=True)
            marker = next_params.get('marker', [''])[0]
            if not next_params or marker in seen_markers or next_link in seen_links:
                raise RetryLimitExceeded(f'Pagination did not advance for {path}')
            seen_links.add(next_link)
            if marker:
                seen_markers.add(marker)
            query = {**filters, **next_params}

    def get_project_limits(self, project_id: str) -> dict[str, Any]:
        sdk = self._get_connection()
        identity = utils.ensure_service_version(sdk.identity, '3')
        project = identity.find_project(project_id, ignore_missing=False)
        compute = sdk.compute
        response = self._request(
            compute,
            self._data_url(compute, 'limits'),
            params={'tenant_id': project.id},
            microversion=self._microversion(compute),
        )
        limits = response.json()['limits']['absolute']
        try:
            network = sdk.network
            path = f'quotas/{quote(project.id, safe="")}/details'
            response = self._request(network, self._data_url(network, path), microversion=self._microversion(network))
            floating_ips = response.json()['quota']['floatingip']
            limits.update(totalFloatingIpsUsed=floating_ips['used'], maxTotalFloatingIps=floating_ips['limit'])
        except Exception:
            self.logger.exception('There was a problem getting network quotas')
        return limits

    def get_os_hypervisors_detail(self) -> list[dict[str, Any]]:
        return self._get_collection(
            self._get_connection().compute, 'os-hypervisors/detail', 'hypervisors', max_microversion='2.88'
        )

    def get_os_hypervisor_uptime(self, hypervisor: dict[str, Any]) -> str | None:
        if (uptime := hypervisor.get('uptime')) is not None:
            return uptime
        compute = self._get_connection().compute
        if utils.supports_microversion(compute, '2.88'):
            # Nova removed the separate uptime API in 2.88; the detail response now carries uptime.
            return None
        path = f'os-hypervisors/{quote(str(hypervisor["id"]), safe="")}/uptime'
        response = self._request(
            compute, self._data_url(compute, path), microversion=self._microversion(compute, '2.88')
        )
        return response.json().get('hypervisor', {}).get('uptime')

    def get_os_aggregates(self) -> list[dict[str, Any]]:
        return self._get_collection(
            self._get_connection().compute, 'os-aggregates', 'aggregates', max_microversion='2.81'
        )

    def get_flavors_detail(self, query_params: dict[str, Any] | None) -> list[dict[str, Any]]:
        flavors = self._get_collection(
            self._get_connection().compute,
            'flavors/detail',
            'flavors',
            params={'is_public': 'None'},
            max_microversion='2.61',
        )
        return [
            flavor for flavor in flavors if all(flavor.get(key) == val for key, val in (query_params or {}).items())
        ]

    def get_networks(self) -> list[dict[str, Any]]:
        networks = self._get_collection(self._get_connection().network, 'networks', 'networks')
        for network in networks:
            if 'project_id' in network:
                network.setdefault('tenant_id', network['project_id'])
        return networks

    def get_servers_detail(self, query_params: dict[str, Any] | None) -> list[dict[str, Any]]:
        servers = self._get_collection(
            self._get_connection().compute,
            'servers/detail',
            'servers',
            params={**(query_params or {}), 'all_tenants': True},
            max_microversion='2.100',
        )
        for server in servers:
            # Inline flavor details use a different wire key than the older flavor list used by the collector.
            flavor = server.get('flavor') or {}
            if 'ephemeral' in flavor:
                flavor.setdefault('OS-FLV-EXT-DATA:ephemeral', flavor['ephemeral'])
        return servers

    def get_server_diagnostics(self, server_id: str) -> dict[str, Any]:
        compute = self._get_connection().compute
        version = self._microversion(compute, '2.48')
        path = f'servers/{quote(server_id, safe="")}/diagnostics'
        response = self._request(compute, self._data_url(compute, path), microversion=version)
        # The named-cloud SDK path exposed only the standardized diagnostics introduced in 2.48.
        if version is None or not discover.version_match((2, 48), discover.normalize_version_number(version)):
            return {}
        payload = response.json()
        return payload.get('diagnostics', payload)


class SimpleApi(AbstractApi):
    def __init__(self, logger, keystone_endpoint, requests_wrapper, limit=DEFAULT_PAGINATED_LIMIT):
        super(SimpleApi, self).__init__(logger)
        self.http = requests_wrapper
        self.keystone_endpoint = keystone_endpoint
        self.timeout = self.http.options['timeout'][0]
        self.paginated_limit = limit
        self.nova_endpoint = None
        self.neutron_endpoint = None
        self.auth_token = None

    def connect(self, user):
        credentials = Authenticator.from_config(self.logger, self.keystone_endpoint, user, self.http)
        self.logger.debug("Nova Url: %s", credentials.nova_endpoint)
        self.nova_endpoint = credentials.nova_endpoint
        self.logger.debug("Neutron Url: %s", credentials.neutron_endpoint)
        self.neutron_endpoint = credentials.neutron_endpoint
        self.auth_token = credentials.auth_token
        self.http.set_header('X-Auth-Token', credentials.auth_token)

    def _make_request(self, url, params=None):
        """
        Generic request handler for OpenStack API requests
        Raises specialized Exceptions for commonly encountered error codes
        """
        self.logger.debug('Request URL and params: %s, %s', url, params)

        try:
            resp = self.http.get(url, params=params)
            resp.raise_for_status()
        except HTTPClientStatusError as e:
            self.logger.debug('Error contacting openstack endpoint: %s', e)
            status = e.response.status_code if e.response is not None else None
            if status == 401:
                self.logger.info('Need to reauthenticate before next check')
                raise AuthenticationNeeded() from e
            if status == 409:
                raise InstancePowerOffFailure() from e
            raise
        except Exception:
            self.logger.exception("Unexpected error contacting openstack endpoint %s", url)
            raise
        jresp = resp.json()
        self.logger.debug("url: %s || response: %s", url, jresp)

        return jresp

    def get_keystone_endpoint(self):
        self._make_request(self.keystone_endpoint)

    def get_nova_endpoint(self):
        self._make_request(self.nova_endpoint)

    def get_neutron_endpoint(self):
        self._make_request(self.neutron_endpoint)

    def get_os_hypervisor_uptime(self, hypervisor):
        hyp_id = hypervisor['id']
        url = '{}/os-hypervisors/{}/uptime'.format(self.nova_endpoint, hyp_id)
        resp = self._make_request(url)
        return resp.get('hypervisor', {}).get('uptime')

    def get_os_aggregates(self):
        url = '{}/os-aggregates'.format(self.nova_endpoint)
        aggregate_list = self._make_request(url)
        return aggregate_list.get('aggregates', [])

    def get_os_hypervisors_detail(self):
        url = '{}/os-hypervisors/detail'.format(self.nova_endpoint)
        hypervisors = self._make_request(url)
        return hypervisors.get('hypervisors', [])

    def get_servers_detail(self, query_params):
        url = '{}/servers/detail'.format(self.nova_endpoint)
        return self._get_paginated_list(url, 'servers', query_params)

    def get_server_diagnostics(self, server_id):
        url = '{}/servers/{}/diagnostics'.format(self.nova_endpoint, server_id)
        return self._make_request(url)

    def get_project_limits(self, tenant_id):
        url = '{}/limits'.format(self.nova_endpoint)
        server_stats = self._make_request(url, params={"tenant_id": tenant_id})
        limits = server_stats.get('limits', {}).get('absolute', {})

        try:
            url = '{}/{}/quotas/{}/details'.format(self.neutron_endpoint, DEFAULT_NEUTRON_API_VERSION, tenant_id)
            network_quotas = self._make_request(url)
        except Exception:
            self.logger.exception('There was a problem getting network quotas')
        else:
            limits['totalFloatingIpsUsed'] = network_quotas['quota']['floatingip']['used']
            limits['maxTotalFloatingIps'] = network_quotas['quota']['floatingip']['limit']

        return limits

    def get_flavors_detail(self, query_params):
        url = '{}/flavors/detail'.format(self.nova_endpoint)
        if query_params is None:
            query_params = {}
        query_params["is_public"] = "none"
        return self._get_paginated_list(url, 'flavors', query_params)

    def _get_paginated_list(self, url, obj, query_params):
        result = []
        query_params = query_params or {}
        query_params['limit'] = self.paginated_limit
        while True:
            retry = 0
            while retry < DEFAULT_MAX_RETRY:
                try:
                    resp = self._make_request(url, params=query_params)
                    break
                except HTTPClientStatusError as e:
                    # Only catch HTTPErrors to enable the retry mechanism.
                    # Other exceptions raised by _make_request (e.g. AuthenticationNeeded) should be caught downstream
                    self.logger.debug(
                        "Error making paginated request to %s, lowering limit from %s to %s: %s",
                        url,
                        query_params['limit'],
                        query_params['limit'] // 2,
                        e,
                    )
                    query_params['limit'] //= 2
                    retry += 1
            else:
                raise RetryLimitExceeded("Reached retry limit while making request to {}".format(url))

            objects = resp.get(obj, [])
            result.extend(objects)
            # If there is no link to the next object, it means we're done.
            # For servers, see https://developer.openstack.org/api-ref/compute/?expanded=list-servers-detailed-detail
            if resp.get("{}_links".format(obj)) is None:
                break

            query_params['marker'] = objects[-1]['id']

        return result

    def get_networks(self):
        url = '{}/{}/networks'.format(self.neutron_endpoint, DEFAULT_NEUTRON_API_VERSION)

        try:
            networks = self._make_request(url)
            return networks.get('networks')
        except Exception as e:
            self.logger.warning('Unable to get the list of all network ids: %s', e)
            raise e

    def get_projects(self):
        """
        Returns all projects in the domain
        """
        url = urljoin(self.keystone_endpoint, "{}/{}".format(DEFAULT_KEYSTONE_API_VERSION, "projects"))
        try:
            r = self._make_request(url)
            return r.get('projects', [])

        except Exception as e:
            self.logger.warning('Unable to get projects: %s', e)
            raise e


class Authenticator(object):
    def __init__(self):
        pass

    @classmethod
    def from_config(cls, logger, keystone_endpoint, user, requests_wrapper):
        # Make Token authentication with explicit unscoped authorization
        identity = cls._get_user_identity(user)
        post_auth_token_resp = cls._post_auth_token(
            logger, keystone_endpoint, identity, requests_wrapper, scope=UNSCOPED_AUTH
        )
        keystone_auth_token = post_auth_token_resp.headers.get('X-Subject-Token')
        if not keystone_auth_token:
            raise KeystoneUnreachable('Keystone did not return an X-Subject-Token header for unscoped authentication')
        # List all projects using retrieved auth token
        requests_wrapper.set_header('X-Auth-Token', keystone_auth_token)
        projects = cls._get_auth_projects(logger, keystone_endpoint, requests_wrapper)

        # For each project, we create an OpenStackProject object that we add to the `project_scopes` dict
        credential_auth_token = None
        credential_project_auth_scope = None
        credential_nova_endpoint = None
        credential_neutron_endpoint = None
        found_admin_credential = False
        for project in projects:
            identity = {"methods": ['token'], "token": {"id": keystone_auth_token}}
            scope = {'project': {'id': project.get('id')}}
            # Make Token authentication with project id scoped authorization
            token_resp = cls._post_auth_token(logger, keystone_endpoint, identity, requests_wrapper, scope=scope)

            # Retrieved token, nova and neutron endpoints
            auth_token = token_resp.headers.get('X-Subject-Token')
            nova_endpoint = cls._get_nova_endpoint(token_resp.json())
            neutron_endpoint = cls._get_neutron_endpoint(token_resp.json())
            roles = cls._get_roles(token_resp.json())
            has_admin_auth = "admin" in roles

            project_auth_scope = {
                'project': {
                    'name': project.get('name'),
                    'id': project.get('id'),
                    'domain': {} if project.get('domain_id') is None else {'id': project.get('domain_id')},
                }
            }

            project_name = project.get('name')
            project_id = project.get('id')

            if not found_admin_credential and project_name is not None and project_id is not None:
                found_admin_credential = has_admin_auth

                credential_auth_token = auth_token
                credential_project_auth_scope = project_auth_scope
                credential_nova_endpoint = nova_endpoint
                credential_neutron_endpoint = neutron_endpoint

        if (
            credential_auth_token
            and credential_project_auth_scope
            and credential_nova_endpoint
            and credential_neutron_endpoint
        ):
            return Credential(
                credential_auth_token,
                credential_project_auth_scope,
                credential_nova_endpoint,
                credential_neutron_endpoint,
            )

        return None

    @staticmethod
    def _post_auth_token(logger, keystone_endpoint, identity, requests_wrapper, scope=UNSCOPED_AUTH):
        auth_url = urljoin(keystone_endpoint, "{}/auth/tokens".format(DEFAULT_KEYSTONE_API_VERSION))
        try:
            payload = {'auth': {'identity': identity, 'scope': scope}}
            resp = requests_wrapper.post(auth_url, json=payload)
            resp.raise_for_status()
            logger.debug("url: %s || response: %s", auth_url, resp.json())
            return resp

        except (HTTPClientStatusError, HTTPClientTimeoutError, HTTPClientConnectionError):
            safe_identity = copy.deepcopy(identity)
            safe_identity['password']['user']['password'] = '********'
            msg = "Failed Keystone auth with identity:{identity} scope:{scope} @{url}".format(
                identity=safe_identity, scope=scope, url=auth_url
            )
            logger.debug(msg)
            raise KeystoneUnreachable(msg)

    @staticmethod
    def _get_auth_projects(logger, keystone_endpoint, requests_wrapper):
        auth_url = ""
        try:
            auth_url = urljoin(keystone_endpoint, "{}/auth/projects".format(DEFAULT_KEYSTONE_API_VERSION))
            resp = requests_wrapper.get(auth_url)
            resp.raise_for_status()
            jresp = resp.json()
            logger.debug("url: %s || response: %s", auth_url, jresp)
            projects = jresp.get('projects')
            return projects
        except (HTTPClientStatusError, HTTPClientTimeoutError, HTTPClientConnectionError) as e:
            msg = "unable to retrieve project list from Keystone auth with identity: @{url}: {ex}".format(
                url=auth_url, ex=e
            )
            logger.debug(msg)
            raise KeystoneUnreachable(msg)

    @staticmethod
    def _get_user_identity(user):
        """
        Parse user identity out of init_config

        To guarantee a uniquely identifiable user, expects
        {"user": {"name": "my_username", "password": "my_password",
                  "domain": {"id": "my_domain_id"}
                  }
        }
        """
        if not (
            user and user.get('name') and user.get('password') and user.get("domain") and user.get("domain").get("id")
        ):
            raise IncompleteIdentity()

        identity = {"methods": ['password'], "password": {"user": user}}
        return identity

    @classmethod
    def _get_neutron_endpoint(cls, json_resp):
        """
        Parse the service catalog returned by the Identity API for an endpoint matching the Neutron service
        Sends a CRITICAL service check when none are found registered in the Catalog
        """
        valid_endpoint = cls._get_valid_endpoint(json_resp, 'neutron', 'network')
        if valid_endpoint:
            return valid_endpoint
        raise MissingNeutronEndpoint()

    @classmethod
    def _get_nova_endpoint(cls, json_resp):
        """
        Parse the service catalog returned by the Identity API for an endpoint matching
        the Nova service with the requested version
        Sends a CRITICAL service check when no viable candidates are found in the Catalog
        """
        valid_endpoint = cls._get_valid_endpoint(json_resp, 'nova', 'compute')
        if valid_endpoint:
            return valid_endpoint
        raise MissingNovaEndpoint()

    @classmethod
    def _get_roles(cls, json_resp):
        """
        Collec the role names returned by the Identity API
        """
        roles_json = json_resp.get('token', {}).get('roles', [])
        role_names = [role.get('name') for role in roles_json]
        return role_names

    @staticmethod
    def _get_valid_endpoint(resp, name, entry_type):
        """
        Parse the service catalog returned by the Identity API for an endpoint matching
        the Nova service with the requested version
        Sends a CRITICAL service check when no viable candidates are found in the Catalog
        """
        catalog = resp.get('token', {}).get('catalog', [])
        for entry in catalog:
            if (
                entry.get('name')
                and entry.get('type')
                and entry.get('name') == name
                and entry.get('type') == entry_type
            ):
                # Collect any endpoints on the public or internal interface
                valid_endpoints = {}
                for ep in entry.get('endpoints'):
                    interface = ep.get('interface', '')
                    if interface in ['public', 'internal']:
                        valid_endpoints[interface] = ep.get('url')

                if valid_endpoints:
                    # Favor public endpoints over internal
                    return valid_endpoints.get('public', valid_endpoints.get('internal'))

        return None


class Credential(object):
    def __init__(self, auth_token, auth_scope, nova_endpoint, neutron_endpoint):
        self.auth_token = auth_token
        self.name = auth_scope.get("project", {}).get("name")
        self.domain_id = auth_scope.get("project", {}).get("domain", {}).get("id")
        self.tenant_id = auth_scope.get("project", {}).get("id")
        self.nova_endpoint = nova_endpoint
        self.neutron_endpoint = neutron_endpoint
