# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import mock
import pytest

from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils.http_protocol import HTTPHeaders
from datadog_checks.openstack_controller.api.api_rest import ApiRest
from datadog_checks.openstack_controller.api.catalog import Catalog

pytestmark = [pytest.mark.unit]


@pytest.mark.parametrize(
    ('resource_name', 'next_signifier', 'first_page'),
    [
        pytest.param(
            'images',
            'next',
            {'images': [{'id': 'a'}], 'next': '/v2/images?marker=a'},
            id='next key',
        ),
        pytest.param(
            'networks',
            'networks_links',
            {'networks': [{'id': 'a'}], 'networks_links': [{'rel': 'next', 'href': '/v2.0/networks?marker=a'}]},
            id='links list',
        ),
    ],
)
@pytest.mark.parametrize(
    ('openstack_config_file_path', 'expected_ids'),
    [
        pytest.param('/etc/openstack/clouds.yaml', ['a', 'b'], id='clouds.yaml follows all pages'),
        pytest.param(None, ['a'], id='keystone_server_url reads only the first page'),
    ],
)
def test_paginated_request_without_limit(
    resource_name, next_signifier, first_page, openstack_config_file_path, expected_ids
):
    pages = {None: first_page, 'a': {resource_name: [{'id': 'b'}]}}
    http = mock.MagicMock()
    http.get.side_effect = lambda url, params, **kwargs: FakeHTTPResponse(json_result=pages[params.get('marker')])
    config = mock.MagicMock(
        paginated_limit=None,
        openstack_config_file_path=openstack_config_file_path,
        nova_microversion=None,
        ironic_microversion=None,
        cinder_microversion=None,
    )
    api = ApiRest(config, mock.MagicMock(), http)

    items = api.make_paginated_request('http://service/resources', resource_name, 'id', next_signifier=next_signifier)

    assert [item['id'] for item in items] == expected_ids
    assert all('limit' not in call.kwargs['params'] for call in http.get.call_args_list)
    assert all(call.kwargs.get('extra_headers', {}) == {} for call in http.get.call_args_list)


def test_paginated_request_stops_when_marker_does_not_advance():
    """A server that ignores `marker` keeps returning the same page; the check must not loop forever."""
    page = {'images': [{'id': 'a'}], 'next': '/v2/images?marker=a'}
    http = mock.MagicMock()
    http.get.side_effect = lambda url, params, **kwargs: FakeHTTPResponse(json_result=page)
    config = mock.MagicMock(
        paginated_limit=None,
        openstack_config_file_path='/etc/openstack/clouds.yaml',
        nova_microversion=None,
        ironic_microversion=None,
        cinder_microversion=None,
    )
    api = ApiRest(config, mock.MagicMock(), http)

    items = api.make_paginated_request('http://service/images', 'images', 'id', next_signifier='next')

    assert [item['id'] for item in items] == ['a']
    assert http.get.call_count == 2


COMPUTE_ROOT = 'http://127.0.0.1:8774/compute/v2.1'
BAREMETAL_ROOT = 'http://127.0.0.1:6385/baremetal'
VOLUME_ROOT = 'http://127.0.0.1:8776/volume/v3/'
CATALOG = [
    {'type': 'compute', 'endpoints': [{'interface': 'public', 'url': COMPUTE_ROOT}]},
    {'type': 'baremetal', 'endpoints': [{'interface': 'public', 'url': BAREMETAL_ROOT}]},
    {'type': 'block-storage', 'endpoints': [{'interface': 'public', 'url': VOLUME_ROOT + 'project'}]},
]


def nova_root(min_version: str, max_version: str) -> dict:
    return {'version': {'id': 'v2.1', 'status': 'CURRENT', 'min_version': min_version, 'version': max_version}}


def make_api(
    roots: dict[str, dict], negotiate: bool = True, **microversions: str | None
) -> tuple[ApiRest, mock.MagicMock]:
    """`ApiRest` scoped to `project`, whose service roots answer with `roots` (a URL missing from it answers 404)."""

    def get(url: str, **kwargs) -> FakeHTTPResponse:
        if url in roots:
            return FakeHTTPResponse(json_result=roots[url])
        if url.rstrip('/') in (COMPUTE_ROOT, BAREMETAL_ROOT, VOLUME_ROOT.rstrip('/')):
            return FakeHTTPResponse(status_code=404)
        return FakeHTTPResponse(json_result={})

    http = mock.MagicMock()
    http.get.side_effect = get
    config = mock.MagicMock(
        paginated_limit=None,
        negotiate_microversions=negotiate,
        openstack_config_file_path='/etc/openstack/clouds.yaml' if negotiate else None,
        endpoint_interface='public',
        endpoint_region_id=None,
    )
    for service in ('nova', 'ironic', 'cinder'):
        setattr(config, f'{service}_microversion', microversions.get(service))
    api = ApiRest(config, mock.MagicMock(), http)
    api._catalog = Catalog(CATALOG, 'public', None)
    api._current_project_id = 'project'
    return api, http


def headers_sent(http: mock.MagicMock, url: str) -> dict[str, str] | None:
    (call,) = [c for c in http.get.call_args_list if c.args[0] == url]
    return call.kwargs.get('extra_headers')


@pytest.mark.parametrize(
    ('resource', 'path', 'negotiated'),
    [('hypervisors', '/os-hypervisors/detail', '2.88'), ('flavors', '/flavors/detail', '2.61')],
)
@pytest.mark.parametrize('configured_limit', [None, 1])
@pytest.mark.parametrize('file_mode', [True, False], ids=['clouds.yaml', 'direct config'])
def test_nova_inventory_pagination(
    resource: str, path: str, negotiated: str, configured_limit: int | None, file_mode: bool
):
    # File-based configurations follow Nova's next links without sending a page-size override.
    url = COMPUTE_ROOT + path
    api, http = make_api({COMPUTE_ROOT: nova_root('2.1', '2.93')}, negotiate=file_mode)
    api.config.paginated_limit = configured_limit
    requests = []
    discover = http.get.side_effect

    def get(url_: str, *, params=None, extra_headers=None) -> FakeHTTPResponse:
        if url_ != url:
            return discover(url_)
        query = dict(params or {})
        requests.append((query, extra_headers))
        if query.get('marker') == 'first':
            return FakeHTTPResponse(json_result={resource: [{'id': 'second'}]})
        return FakeHTTPResponse(
            json_result={
                resource: [{'id': 'first'}],
                f'{resource}_links': [{'rel': 'next', 'href': f'{url}?marker=first'}],
            }
        )

    http.get.side_effect = get

    items = (api.get_compute_hypervisors if resource == 'hypervisors' else api.get_compute_flavors)()

    if file_mode:
        headers = {'OpenStack-API-Version': f'compute {negotiated}', 'X-OpenStack-Nova-API-Version': negotiated}
        assert requests == [({}, headers), ({'marker': 'first'}, headers)]
        assert [item['id'] for item in items] == ['first', 'second']
    else:
        assert requests == [({}, None)]
        assert [item['id'] for item in items] == ['first']


def test_nova_hypervisors_before_pagination_support():
    # Nova before 2.33 has no hypervisor pagination parameters or next links.
    url = COMPUTE_ROOT + '/os-hypervisors/detail'
    api, http = make_api({COMPUTE_ROOT: nova_root('2.1', '2.32'), url: {'hypervisors': [{'id': 1}]}})
    api.config.paginated_limit = 1

    assert api.get_compute_hypervisors() == [{'id': 1}]
    (request,) = [c for c in http.get.call_args_list if c.args[0] == url]
    assert not request.kwargs.get('params')
    assert request.kwargs['extra_headers']['OpenStack-API-Version'] == 'compute 2.32'


@pytest.mark.parametrize('max_version', ['2.53', '2.87'])
def test_clouds_yaml_requests_uuid_hypervisor_uptime(max_version: str):
    # The uptime endpoint accepts UUIDs only at microversion 2.53 or later.
    hypervisor = {'id': 'f010080b-ad13-4f38-a6e0-22140e2bcd74', 'uptime': 'up 1 day, load average: 0.29, 0.36, 0.35'}
    url = f"{COMPUTE_ROOT}/os-hypervisors/{hypervisor['id']}/uptime"
    api, http = make_api({COMPUTE_ROOT: nova_root('2.1', max_version)})
    discover = http.get.side_effect

    def get(request_url: str, *, extra_headers: dict[str, str] | None = None) -> FakeHTTPResponse:
        if request_url != url:
            return discover(request_url)
        if (extra_headers or {}).get('OpenStack-API-Version') != f'compute {max_version}':
            return FakeHTTPResponse(status_code=404)
        return FakeHTTPResponse(json_result={'hypervisor': hypervisor})

    http.get.side_effect = get

    assert api.get_compute_hypervisor_uptime(hypervisor['id']) == hypervisor


def test_microversion_discovery_uses_each_project_endpoint():
    # A new project catalog can select a different Nova server; the earlier version must not carry over.
    first = COMPUTE_ROOT
    second = 'http://127.0.0.1:8775/compute/v2.1'
    api, http = make_api({first + '/': nova_root('2.1', '2.93'), second: nova_root('2.1', '2.60')})
    catalogs = [
        [{'type': 'compute', 'endpoints': [{'interface': 'public', 'url': endpoint}]}]
        for endpoint in (first + '/project', second, second + '/other')
    ]
    http.post.side_effect = [
        FakeHTTPResponse(json_result={'token': {'catalog': catalog}}, headers={'X-Subject-Token': 'test'})
        for catalog in catalogs
    ]
    for project_id in ('project', 'next', 'other'):
        api.authorize_project(project_id)
        api.get_compute_servers(project_id)

    assert [c.args[0].rstrip('/') for c in http.get.call_args_list if not c.args[0].endswith('/servers/detail')] == [
        first,
        second,
    ]
    assert [
        c.kwargs['extra_headers']['OpenStack-API-Version']
        for c in http.get.call_args_list
        if c.args[0].endswith('/servers/detail')
    ] == ['compute 2.93', 'compute 2.60', 'compute 2.60']


CINDER_ROOT = VOLUME_ROOT.removesuffix('/v3/')


@pytest.mark.parametrize(
    ('catalog_url', 'advertised_url', 'file_mode', 'resource_root'),
    [
        pytest.param(CINDER_ROOT, VOLUME_ROOT, True, VOLUME_ROOT.rstrip('/'), id='unversioned catalog'),
        pytest.param(CINDER_ROOT, '/volume/v3/', True, VOLUME_ROOT.rstrip('/'), id='relative version link'),
        pytest.param(CINDER_ROOT + '/project', 'v3/', True, VOLUME_ROOT + 'project', id='unversioned project URL'),
        pytest.param(VOLUME_ROOT + 'project', VOLUME_ROOT, True, VOLUME_ROOT + 'project', id='versioned project URL'),
        pytest.param(CINDER_ROOT, VOLUME_ROOT, False, CINDER_ROOT, id='direct config unchanged'),
        pytest.param(CINDER_ROOT, 'http://other.example/v3/', True, CINDER_ROOT, id='different host ignored'),
        pytest.param(CINDER_ROOT, 'http://127.0.0.1:8777/v3/', True, CINDER_ROOT, id='different port ignored'),
        pytest.param(CINDER_ROOT, 'http://[invalid', True, CINDER_ROOT, id='malformed link ignored'),
        pytest.param(CINDER_ROOT, None, True, CINDER_ROOT, id='missing link ignored'),
    ],
)
def test_cinder_discovered_resource_url(
    catalog_url: str, advertised_url: str | None, file_mode: bool, resource_root: str
):
    discovery = catalog_url.removesuffix('project') if catalog_url.endswith('/project') else CINDER_ROOT
    version = {'id': 'v3.0', 'status': 'CURRENT', 'min_version': '3.0', 'version': '3.70'}
    if advertised_url is not None:
        version['links'] = [{'rel': 'self', 'href': advertised_url}]
    api, http = make_api(
        {
            discovery: {'versions': [version]},
            resource_root + '/volumes/detail': {'volumes': [{'id': 'volume'}]},
            resource_root + '/snapshots/detail': {'snapshots': [{'id': 'snapshot'}]},
        },
        negotiate=file_mode,
    )
    api._catalog = Catalog(
        [{'type': 'block-storage', 'endpoints': [{'interface': 'public', 'url': catalog_url}]}], 'public', None
    )

    assert api.get_block_storage_volumes('project') == [{'id': 'volume'}]
    assert api.get_block_storage_snapshots('project') == [{'id': 'snapshot'}]
    assert [call.args[0] for call in http.get.call_args_list] == (
        ([discovery] if file_mode else []) + [resource_root + '/volumes/detail', resource_root + '/snapshots/detail']
    )
    assert headers_sent(http, resource_root + '/volumes/detail') == (
        {'OpenStack-API-Version': 'volume 3.70'} if file_mode else None
    )


@pytest.mark.parametrize('file_mode', [True, False], ids=['clouds.yaml', 'direct config'])
@pytest.mark.parametrize('suffix', ['', '/'], ids=['bare version', 'trailing slash'])
def test_versioned_glance_and_ironic_catalogs(file_mode: bool, suffix: str):
    # A versioned catalog must preserve the proxy prefix and the negotiated Ironic range.
    glance = 'http://127.0.0.1:9292/proxy/image/v2'
    ironic = 'http://127.0.0.1:6385/proxy/baremetal/v1'
    image_root = glance if file_mode else f'{glance}{suffix}/v2'
    baremetal_root = ironic if file_mode else f'{ironic}{suffix}/v1'
    api, http = make_api(
        {
            ironic + suffix: {'version': {'id': 'v1', 'min_version': '1.1', 'version': '1.42'}},
            image_root + '/images': {'images': [{'id': 'image'}]},
            image_root + '/images/image/members': {'members': [{'member_id': 'member'}]},
            baremetal_root + '/nodes/detail': {'nodes': [{'uuid': 'node', 'provision_state': 'active'}]},
            baremetal_root + '/ports/detail': {'ports': [{'uuid': 'port'}]},
        },
        negotiate=file_mode,
    )
    api._catalog = Catalog(
        [
            {'type': service, 'endpoints': [{'interface': 'public', 'url': url + suffix}]}
            for service, url in [('image', glance), ('baremetal', ironic)]
        ],
        'public',
        None,
    )

    assert api.get_glance_images() == [{'id': 'image'}]
    assert api.get_glance_members('image') == [{'member_id': 'member'}]
    assert api.get_baremetal_nodes() == [{'uuid': 'node', 'provision_state': 'active'}]
    assert api.get_baremetal_ports() == [{'uuid': 'port'}]
    assert [call.args[0] for call in http.get.call_args_list].count(ironic + suffix) == int(file_mode)
    assert headers_sent(http, baremetal_root + '/nodes/detail') == (
        {'OpenStack-API-Version': 'baremetal 1.42', 'X-OpenStack-Ironic-API-Version': '1.42'} if file_mode else None
    )


@pytest.mark.parametrize(
    ('file_mode', 'configured', 'server_max', 'path', 'negotiated'),
    [
        pytest.param(True, '1.80', '1.42', '/v1/nodes/detail', '1.42', id='server cap below cutoff'),
        pytest.param(True, '1.42', '1.43', '/v1/nodes', '1.43', id='first version with detail query'),
        pytest.param(True, None, '1.109', '/v1/nodes', '1.109', id='three-digit minor version'),
        pytest.param(True, '1.80', None, '/v1/nodes', None, id='discovery fails'),
        pytest.param(False, '1.42', '1.109', '/v1/nodes/detail', None, id='direct legacy route'),
        pytest.param(False, '1.80', '1.42', '/v1/nodes', None, id='direct detail query'),
    ],
)
def test_ironic_nodes_path_matches_microversion(
    file_mode: bool,
    configured: str | None,
    server_max: str | None,
    path: str,
    negotiated: str | None,
    record_http_get_headers: list[tuple[str, HTTPHeaders]],
):
    # Ironic rejects the detail query below 1.43, even when the configured version is higher.
    url = BAREMETAL_ROOT + path
    nodes = [{'uuid': 'node', 'provision_state': 'active'}]
    http = FakeHTTPClient()
    http.register_response('GET', url, FakeHTTPResponse(json_result={'nodes': nodes}))
    discovery_response = (
        FakeHTTPResponse(json_result={'default_version': {'id': 'v1', 'min_version': '1.1', 'version': server_max}})
        if server_max
        else FakeHTTPResponse(status_code=404)
    )
    http.register_response('GET', BAREMETAL_ROOT, discovery_response)
    config = mock.MagicMock(
        paginated_limit=None,
        negotiate_microversions=file_mode,
        openstack_config_file_path='/etc/openstack/clouds.yaml' if file_mode else None,
        endpoint_interface='public',
        endpoint_region_id=None,
        ironic_microversion=configured,
        nova_microversion=None,
        cinder_microversion=None,
    )
    api = ApiRest(config, mock.MagicMock(), http)
    api._catalog = Catalog(CATALOG, 'public', None)
    api._current_project_id = 'project'

    assert api.get_baremetal_nodes() == [{'uuid': 'node', 'provision_state': 'active'}]
    assert [req.url for req in http.requests] == ([BAREMETAL_ROOT] if file_mode else []) + [url]
    assert http.requests[-1].options['params'] == ({'detail': True} if path == '/v1/nodes' else {})
    (headers,) = [headers for request_url, headers in record_http_get_headers if request_url == url]
    assert headers['X-OpenStack-Ironic-API-Version'] == (negotiated or configured)


@pytest.mark.parametrize(
    ('file_mode', 'catalog_url', 'advertised_url', 'resource_root'),
    [
        pytest.param(
            True,
            COMPUTE_ROOT.removesuffix('/v2.1') + '/project',
            'v2.1/',
            COMPUTE_ROOT + '/project',
            id='unversioned project URL',
        ),
        pytest.param(
            True, COMPUTE_ROOT.removesuffix('/v2.1'), COMPUTE_ROOT + '/', COMPUTE_ROOT, id='unversioned catalog'
        ),
        pytest.param(
            True, COMPUTE_ROOT + '/project', COMPUTE_ROOT + '/', COMPUTE_ROOT + '/project', id='versioned project URL'
        ),
        pytest.param(
            False,
            COMPUTE_ROOT.removesuffix('/v2.1'),
            COMPUTE_ROOT + '/',
            COMPUTE_ROOT.removesuffix('/v2.1'),
            id='direct unchanged',
        ),
        pytest.param(
            True,
            COMPUTE_ROOT.removesuffix('/v2.1'),
            'http://other.example/v2.1/',
            COMPUTE_ROOT.removesuffix('/v2.1'),
            id='different origin ignored',
        ),
        pytest.param(
            True,
            COMPUTE_ROOT.removesuffix('/v2.1'),
            'http://[invalid',
            COMPUTE_ROOT.removesuffix('/v2.1'),
            id='malformed link ignored',
        ),
    ],
)
def test_nova_discovered_resource_url(file_mode: bool, catalog_url: str, advertised_url: str, resource_root: str):
    # Unversioned file-mode catalogs need the same vetted version path for all Nova requests in a scope.
    discovery = catalog_url.removesuffix('project')
    version = nova_root('2.1', '2.93')['version']
    version['links'] = [{'rel': 'self', 'href': advertised_url}]
    api, http = make_api(
        {
            discovery: {'versions': [version]},
            resource_root + '/limits': {'limits': {'absolute': {'maxTotalInstances': 10}}},
            resource_root + '/servers/detail': {'servers': [{'id': 'server'}]},
        },
        negotiate=file_mode,
    )
    api._catalog = Catalog(
        [{'type': 'compute', 'endpoints': [{'interface': 'public', 'url': catalog_url}]}], 'public', None
    )

    assert api.get_compute_limits('project') == {'absolute': {'maxTotalInstances': 10}}
    assert api.get_compute_servers('project') == [{'id': 'server'}]
    urls = [call.args[0] for call in http.get.call_args_list]
    assert urls.count(discovery) == int(file_mode)
    assert [url for url in urls if url != discovery] == [resource_root + '/limits', resource_root + '/servers/detail']
    assert headers_sent(http, resource_root + '/servers/detail') == (
        {'OpenStack-API-Version': 'compute 2.93', 'X-OpenStack-Nova-API-Version': '2.93'} if file_mode else None
    )


@pytest.mark.parametrize(
    ('file_mode', 'network_suffix', 'load_balancer_suffix', 'network_version', 'load_balancer_version'),
    [
        pytest.param(True, '/v2.0/', '/v2/', '/v2.0', '/v2', id='versioned catalog'),
        pytest.param(True, '/v2.0', '/v2.0/', '/v2.0', '/v2.0', id='octavia version alias'),
        pytest.param(True, '', '', '/v2.0', '/v2', id='unversioned catalog'),
        pytest.param(False, '/v2.0', '/v2.0', '/v2.0/v2.0', '/v2.0/v2', id='direct config unchanged'),
    ],
)
def test_network_and_load_balancer_catalog_versions(
    file_mode: bool, network_suffix: str, load_balancer_suffix: str, network_version: str, load_balancer_version: str
):
    # Every collector needs the catalog's proxy prefix and version without adding a second version.
    network = 'http://127.0.0.1:9696/proxy/neutron'
    load_balancer = 'http://127.0.0.1:9876/proxy/octavia'
    api, http = make_api({}, negotiate=file_mode)
    api._catalog = Catalog(
        [
            {'type': 'network', 'endpoints': [{'interface': 'public', 'url': network + network_suffix}]},
            {
                'type': 'load-balancer',
                'endpoints': [{'interface': 'public', 'url': load_balancer + load_balancer_suffix}],
            },
        ],
        'public',
        None,
    )

    api.get_network_agents()
    api.get_network_networks('project')
    api.get_network_quota('project')
    api.get_load_balancer_loadbalancers('project')
    api.get_load_balancer_loadbalancer_stats('lb')
    api.get_load_balancer_listeners('project')
    api.get_load_balancer_listener_stats('listener')
    api.get_load_balancer_pools('project')
    api.get_load_balancer_pool_members('pool', 'project')
    api.get_load_balancer_healthmonitors('project')
    api.get_load_balancer_quotas('project')
    api.get_load_balancer_amphorae('project')
    api.get_load_balancer_amphora_stats('amphora')

    assert [call.args[0] for call in http.get.call_args_list] == [
        f'{network}{network_version}{path}' for path in ('/agents', '/networks', '/quotas/project')
    ] + [
        f'{load_balancer}{load_balancer_version}{path}'
        for path in (
            '/lbaas/loadbalancers',
            '/lbaas/loadbalancers/lb/stats',
            '/lbaas/listeners',
            '/lbaas/listeners/listener/stats',
            '/lbaas/pools',
            '/lbaas/pools/pool/members',
            '/lbaas/healthmonitors',
            '/lbaas/quotas',
            '/octavia/amphorae',
            '/octavia/amphorae/amphora/stats',
        )
    ]


@pytest.mark.parametrize(
    ('resource', 'path'), [('members', '/pools/pool/members'), ('healthmonitors', '/healthmonitors')]
)
@pytest.mark.parametrize('file_mode', [True, False], ids=['clouds.yaml', 'direct config'])
def test_octavia_member_and_healthmonitor_pagination(resource: str, path: str, file_mode: bool):
    # Follow Octavia's next links for file-based configurations without sending a page-size override.
    endpoint = 'http://127.0.0.1:9876/octavia'
    url = endpoint + '/v2/lbaas' + path
    api, http = make_api({}, negotiate=file_mode)
    api._catalog = Catalog(
        [{'type': 'load-balancer', 'endpoints': [{'interface': 'public', 'url': endpoint}]}], 'public', None
    )
    api.config.paginated_limit = 1
    queries = []

    def get(url_: str, *, params: dict[str, str], **kwargs) -> FakeHTTPResponse:
        assert url_ == url
        queries.append(dict(params))
        if params.get('marker') == 'first':
            return FakeHTTPResponse(json_result={resource: [{'id': 'second'}]})
        return FakeHTTPResponse(
            json_result={
                resource: [{'id': 'first'}],
                f'{resource}_links': [{'rel': 'next', 'href': f'{url}?marker=first'}],
            }
        )

    http.get.side_effect = get
    if resource == 'members':
        rows = api.get_load_balancer_pool_members('pool', 'project')
    else:
        rows = api.get_load_balancer_healthmonitors('project')

    assert [row['id'] for row in rows] == (['first', 'second'] if file_mode else ['first'])
    assert queries == [{'project_id': 'project'}] + (
        [{'project_id': 'project', 'marker': 'first'}] if file_mode else []
    )


@pytest.mark.parametrize('terminal_links', [[], [{'rel': 'previous'}]], ids=['empty links', 'no next link'])
@pytest.mark.parametrize('limit', [None, 1], ids=['default', 'explicit limit'])
def test_heat_pagination_terminal_links(terminal_links: list[dict[str, str]], limit: int | None):
    # Heat's terminal links do not imply another page when no limit is configured.
    endpoint = 'http://127.0.0.1:8004/v1/project'
    url = endpoint + '/stacks'
    api, http = make_api({})
    api._catalog = Catalog(
        [{'type': 'orchestration', 'endpoints': [{'interface': 'public', 'url': endpoint}]}], 'public', None
    )
    api.config.paginated_limit = limit
    pages = {
        None: {'stacks': [{'id': 'first'}], 'links': [{'rel': 'next', 'href': f'{url}?marker=first'}]},
        'first': {'stacks': [{'id': 'second'}], 'links': terminal_links},
        'second': {'stacks': []},
    }
    markers = []

    def get(request_url: str, *, params: dict[str, int | str], **kwargs) -> FakeHTTPResponse:
        assert request_url == url
        assert params.get('limit') == limit
        marker = params.get('marker')
        markers.append(marker)
        return FakeHTTPResponse(json_result=pages[marker])

    http.get.side_effect = get

    assert api.get_heat_stacks('project') == [{'id': 'first'}, {'id': 'second'}]
    assert markers == ([None, 'first'] if limit is None else [None, 'first', 'second'])


@pytest.mark.parametrize(
    ('request_resource', 'url', 'roots', 'expected'),
    [
        pytest.param(
            lambda api: api.get_compute_servers('project'),
            COMPUTE_ROOT + '/servers/detail',
            {COMPUTE_ROOT: nova_root('2.1', '2.93')},
            {'X-OpenStack-Nova-API-Version': '2.93', 'OpenStack-API-Version': 'compute 2.93'},
            id='server maximum below the preferred version',
        ),
        pytest.param(
            lambda api: api.get_compute_server_diagnostics('server'),
            COMPUTE_ROOT + '/servers/server/diagnostics',
            {COMPUTE_ROOT: nova_root('2.1', '2.93')},
            {'X-OpenStack-Nova-API-Version': '2.48', 'OpenStack-API-Version': 'compute 2.48'},
            id='preferred version below the server maximum',
        ),
        pytest.param(
            lambda api: api.get_compute_server_diagnostics('server'),
            COMPUTE_ROOT + '/servers/server/diagnostics',
            {COMPUTE_ROOT: nova_root('2.50', '2.93')},
            {},
            id='preferred version below the server minimum',
        ),
        pytest.param(
            lambda api: api.get_compute_limits('project'),
            COMPUTE_ROOT + '/limits',
            {COMPUTE_ROOT: nova_root('2.1', '2.93')},
            None,
            id='resource without a preferred version',
        ),
        pytest.param(
            lambda api: api.get_baremetal_conductors(),
            BAREMETAL_ROOT + '/v1/conductors',
            {BAREMETAL_ROOT: {'default_version': {'id': 'v1', 'min_version': '1.1', 'version': '1.80'}}},
            {'X-OpenStack-Ironic-API-Version': '1.49', 'OpenStack-API-Version': 'baremetal 1.49'},
            id='ironic',
        ),
        pytest.param(
            lambda api: api.get_block_storage_volumes('project'),
            VOLUME_ROOT + 'project/volumes/detail',
            {VOLUME_ROOT: {'versions': [{'id': 'v3.0', 'status': 'CURRENT', 'min_version': '3.0', 'version': '3.70'}]}},
            {'OpenStack-API-Version': 'volume 3.70'},
            id='cinder',
        ),
        pytest.param(
            lambda api: api.get_compute_servers('project'),
            COMPUTE_ROOT + '/servers/detail',
            {},
            None,
            id='version discovery fails',
        ),
        pytest.param(
            lambda api: api.get_compute_servers('project'),
            COMPUTE_ROOT + '/servers/detail',
            {COMPUTE_ROOT: nova_root('', '')},
            None,
            id='service without microversions',
        ),
        pytest.param(
            lambda api: api.get_block_storage_volumes('project'),
            VOLUME_ROOT + 'project/volumes/detail',
            {
                VOLUME_ROOT: {
                    'versions': [
                        {'id': 'v2.0', 'status': 'DEPRECATED', 'min_version': '', 'version': ''},
                        {'id': 'v3.0', 'status': 'CURRENT', 'min_version': '3.0', 'version': '3.70'},
                    ]
                }
            },
            {'OpenStack-API-Version': 'volume 3.70'},
            id='cinder current version among several',
        ),
        pytest.param(
            lambda api: api.get_compute_servers('project'),
            COMPUTE_ROOT + '/servers/detail',
            {COMPUTE_ROOT: [{'id': 'v2.1'}]},
            None,
            id='unexpected version document',
        ),
    ],
)
def test_clouds_yaml_selects_microversion_within_server_range(request_resource, url, roots, expected):
    """File-based requests use a resource preference when it fits the server's supported range."""
    api, http = make_api(roots)

    request_resource(api)

    assert headers_sent(http, url) == expected


@pytest.mark.parametrize(
    ('negotiate', 'expected'),
    [
        # A supported resource preference overrides the instance header in file-based configurations.
        pytest.param(
            True,
            {'X-OpenStack-Nova-API-Version': '2.93', 'OpenStack-API-Version': 'compute 2.93'},
            id='clouds.yaml instance',
        ),
        pytest.param(False, None, id='keystone_server_url instance'),
    ],
)
def test_configured_microversion(negotiate, expected):
    api, http = make_api({COMPUTE_ROOT: nova_root('2.1', '2.93')}, negotiate=negotiate, nova='2.60')

    api.get_compute_servers('project')

    assert headers_sent(http, COMPUTE_ROOT + '/servers/detail') == expected
    assert any(c.args[0] == COMPUTE_ROOT for c in http.get.call_args_list) == negotiate


@pytest.mark.parametrize(
    ('negotiate', 'expected'),
    [
        pytest.param(True, 'available', id='clouds.yaml instance'),
        pytest.param(False, None, id='keystone_server_url instance'),
    ],
)
def test_null_provision_state(negotiate, expected):
    """File-based configurations report Ironic's pre-1.2 null state as `available`; direct configs leave it null."""
    api, http = make_api({}, negotiate=negotiate)
    nodes_url = BAREMETAL_ROOT + '/v1/nodes/detail'
    default_get = http.get.side_effect
    http.get.side_effect = lambda url, **kwargs: (
        FakeHTTPResponse(json_result={'nodes': [{'uuid': 'n', 'provision_state': None}]})
        if url == nodes_url
        else default_get(url, **kwargs)
    )

    (node,) = api.get_baremetal_nodes()

    assert node['provision_state'] == expected
