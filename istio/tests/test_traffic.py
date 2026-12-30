# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import pytest

from datadog_checks.base.stubs import tagger
from datadog_checks.base.utils.http_exceptions import HTTPClientConnectionError
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.istio import Istio

from . import common
from .utils import get_response

ENDPOINT = 'http://localhost:15020/stats/prometheus'
POD_UID = 'a9f1c2d4'
REQUEST_COUNT = 'kubernetes.traffic.request.count'

LABELS = {
    'reporter': 'source',
    'source_workload': 'web',
    'source_workload_namespace': 'shop',
    'source_principal': 'spiffe://cluster.local/ns/shop/sa/web-sa',
    'destination_workload': 'api-v1',
    'destination_workload_namespace': 'backend',
    'destination_principal': 'spiffe://cluster.local/ns/backend/sa/api-sa',
    'destination_service': 'api.backend.svc.cluster.local',
    'destination_service_name': 'api',
    'destination_service_namespace': 'backend',
    'destination_version': 'v1',
    'request_protocol': 'http',
    'response_code': '200',
    'grpc_response_status': '',
    'response_flags': '-',
    'connection_security_policy': 'mutual_tls',
}
CLIENT_TAGS = ['client_kube_namespace:shop', 'client_workload_name:web', 'client_kube_service_account:web-sa']
SERVER_TAGS = ['server_kube_namespace:backend', 'server_workload_name:api-v1', 'server_kube_service_account:api-sa']
BASE_TAGS = ['proxy:istio', 'pod_name:web-1']
OK_TAGS = ['error_source:none', 'http_status_code:200', 'mtls:true']


def series(name, value, **labels):
    rendered = ','.join(f'{k}="{v}"' for k, v in {**LABELS, **labels}.items())
    return f'{name}{{{rendered}}} {value}\n'


def requests(*samples):
    return '# TYPE istio_requests_total counter\n' + ''.join(
        series('istio_requests_total', value, **labels) for value, labels in samples
    )


def histogram(name, buckets, **labels):
    return f'# TYPE {name} histogram\n' + ''.join(
        series(f'{name}_bucket', value, le=bound, **labels) for bound, value in buckets.items()
    )


@pytest.fixture(autouse=True)
def reset_tagger():
    tagger.reset()
    yield
    tagger.reset()


@pytest.fixture
def scrape(aggregator, dd_run_check, fake_http_response):
    """Run one check instance against successive payloads, and keep only what the last run submitted."""
    checks = {}

    def run(*payloads, endpoint_option='istio_mesh_endpoint', **options):
        if 'check' not in checks:
            instance = {
                endpoint_option: ENDPOINT,
                'use_openmetrics': True,
                'collect_kubernetes_traffic': True,
                'kubernetes_traffic_pod_name': 'web-1',
                **options,
            }
            checks['check'] = Istio(common.CHECK_NAME, {}, [instance])
        for payload in payloads:
            aggregator.reset()
            fake_http_response(ENDPOINT, payload)
            dd_run_check(checks['check'])
        return aggregator

    return run


def submitted_tags(aggregator, name=REQUEST_COUNT):
    (metric,) = aggregator.metrics(name)
    return set(metric.tags)


def test_off_by_default(aggregator, dd_run_check, fake_http_response):
    check = Istio(common.CHECK_NAME, {}, [{'istio_mesh_endpoint': ENDPOINT, 'use_openmetrics': True}])
    for value in (1, 5):
        fake_http_response(ENDPOINT, requests((value, {})))
        dd_run_check(check)

    assert not [name for name in aggregator.metric_names if name.startswith('kubernetes.traffic.')]


@pytest.mark.parametrize(
    'version, filename', [('1.5', 'istio-proxy.txt'), ('1.5', 'istio-merged.txt')], ids=['proxy', 'merged']
)
def test_istio_metrics_do_not_change(aggregator, dd_run_check, fake_http_response, version, filename):
    def collect(**options):
        aggregator.reset()
        instance = {'istio_mesh_endpoint': ENDPOINT, 'use_openmetrics': True, **options}
        check = Istio(common.CHECK_NAME, {}, [instance])
        for _ in range(2):
            fake_http_response(ENDPOINT, get_response(version, filename))
            dd_run_check(check)
        return [
            (m.name, m.type, m.value, sorted(m.tags), m.hostname, m.flush_first_value)
            for name in sorted(aggregator.metric_names)
            if name.startswith('istio.')
            for m in aggregator.metrics(name)
        ]

    expected = collect()

    assert expected
    assert collect(collect_kubernetes_traffic=True, kubernetes_traffic_pod_name='web-1') == expected


def test_details_label_does_not_reach_istio_metrics(scrape):
    """Dropping the label from two series must not leave two totals with the same tags."""
    aggregator = scrape(
        requests(
            (3, {'response_code': '403', 'response_code_details': 'via_upstream'}),
            (4, {'response_code': '403', 'response_code_details': 'authz_denied'}),
        )
    )

    (metric,) = aggregator.metrics('istio.mesh.request.count')
    assert metric.value == 7
    assert not [tag for tag in metric.tags if tag.startswith('response_code_details')]


def test_client_proxy_tags(scrape):
    tagger.set_tags({f'kubernetes_pod_uid://{POD_UID}': ['kube_deployment:web-owner', 'kube_namespace:shop']})

    aggregator = scrape(requests((1, {})), requests((5, {})), kubernetes_traffic_pod_uid=POD_UID, tags=['team:a'])

    assert submitted_tags(aggregator) == {
        *BASE_TAGS,
        *SERVER_TAGS,
        *OK_TAGS,
        'team:a',
        'reporter:client',
        'protocol:http',
        'client_kube_namespace:shop',
        'client_kube_service_account:web-sa',
        # From the pod's owner, not from Istio's name for it
        'client_workload_kind:deployment',
        'client_workload_name:web-owner',
        'client_kube_deployment:web-owner',
        'server_kube_service:api',
    }
    aggregator.assert_metric(REQUEST_COUNT, value=4, metric_type=aggregator.COUNT)


def test_server_proxy_tags(scrape):
    """The server's proxy cannot tell which Service was called."""
    tagger.set_tags({f'kubernetes_pod_uid://{POD_UID}': ['kube_deployment:api', 'kube_argo_rollout:api']})
    labels = {'reporter': 'destination'}

    aggregator = scrape(requests((1, labels)), requests((5, labels)), kubernetes_traffic_pod_uid=POD_UID)

    assert submitted_tags(aggregator) == {
        *BASE_TAGS,
        *CLIENT_TAGS,
        *OK_TAGS,
        'reporter:server',
        'protocol:http',
        'server_kube_namespace:backend',
        'server_kube_service_account:api-sa',
        'server_workload_kind:rollout',
        'server_workload_name:api',
        'server_kube_argo_rollout:api',
    }


@pytest.mark.parametrize(
    'endpoint_option, reporter, expected_reporter',
    [('waypoint_endpoint', 'waypoint', 'waypoint'), ('ztunnel_endpoint', 'source', 'client')],
)
def test_ambient_proxy_is_neither_end(scrape, endpoint_option, reporter, expected_reporter):
    tagger.set_tags({f'kubernetes_pod_uid://{POD_UID}': ['kube_deployment:the-proxy']})
    # ztunnel follows the OpenMetrics naming, and requires the end marker
    header = '# TYPE istio_tcp_connections_opened counter\n'
    name = 'istio_tcp_connections_opened_total'
    payloads = [header + series(name, value, reporter=reporter) + '# EOF\n' for value in (1, 3)]

    aggregator = scrape(
        *payloads, endpoint_option=endpoint_option, kubernetes_traffic_pod_uid=POD_UID, use_latest_spec=True
    )

    assert submitted_tags(aggregator, 'kubernetes.traffic.tcp.connections_opened') == {
        *BASE_TAGS,
        *CLIENT_TAGS,
        *SERVER_TAGS,
        f'reporter:{expected_reporter}',
        'protocol:http',
        'server_kube_service:api',
        'error_source:none',
        'mtls:true',
    }


@pytest.mark.parametrize(
    'labels, expected',
    [
        pytest.param(
            {
                'destination_workload': 'unknown',
                'destination_workload_namespace': 'other',
                'destination_principal': 'unknown',
            },
            {'server_kube_namespace:backend', 'server_kube_service:api'},
            id='no endpoint chosen',
        ),
        pytest.param(
            {
                'destination_workload': 'unknown',
                'destination_workload_namespace': 'unknown',
                'destination_service': 'api.backend.svc.cluster.local',
                'destination_service_name': 'api.backend.svc.cluster.local',
                'destination_service_namespace': 'unknown',
            },
            {'server_entity:unknown'},
            id='host header without a service',
        ),
        pytest.param(
            {'destination_service': 'example.com', 'destination_service_name': 'BlackHoleCluster'},
            {'server_entity:world'},
            id='blocked external host',
        ),
        pytest.param(
            {
                'destination_workload': 'unknown',
                'destination_workload_namespace': 'unknown',
                'destination_service': 'example.com',
                'destination_service_name': 'example.com',
            },
            {'server_entity:world'},
            id='service entry',
        ),
    ],
)
def test_server_identity(scrape, labels, expected):
    aggregator = scrape(requests((1, labels)), requests((5, labels)))

    assert {tag for tag in submitted_tags(aggregator) if tag.startswith('server_')} == expected


def test_client_outside_the_mesh(scrape):
    labels = {
        'reporter': 'destination',
        'source_workload': 'unknown',
        'source_workload_namespace': 'unknown',
        'source_principal': 'unknown',
        'connection_security_policy': 'none',
    }

    tags = submitted_tags(scrape(requests((1, labels)), requests((5, labels))))

    assert {tag for tag in tags if tag.startswith('client_')} == {'client_entity:unknown'}
    assert 'mtls:false' in tags


def test_error_tags(scrape):
    """A gRPC denial looks like a success on the server's proxy, unless the details are exposed."""
    labels = {'reporter': 'destination', 'response_code_details': 'authz_denied'}

    tags = submitted_tags(scrape(requests((1, labels)), requests((5, labels))))

    assert {'error_source:proxy', 'error_reason:authz_denied', 'http_status_code:200'} <= tags
    assert not [tag for tag in tags if tag.startswith(('grpc_status_code', 'response_code_details'))]


@pytest.mark.parametrize(
    'labels, expected',
    [
        ({'response_code': '0'}, 'http_status_code:0'),
        ({'response_code': '42836664'}, 'http_status_code:other'),
        ({'grpc_response_status': '7'}, 'grpc_status_code:7'),
        ({'grpc_response_status': '99'}, 'grpc_status_code:other'),
    ],
)
def test_status_codes_are_bounded(scrape, labels, expected):
    assert expected in submitted_tags(scrape(requests((1, labels)), requests((5, labels))))


def test_raw_series_are_summed_by_increase(scrape):
    """Series that differ only by a dropped label have unrelated totals."""
    aggregator = scrape(
        requests((1000, {}), (10, {'destination_version': 'v2'})),
        requests((1003, {}), (12, {'destination_version': 'v2'})),
    )

    aggregator.assert_metric(REQUEST_COUNT, value=5, count=1)


def test_first_scrape_is_a_baseline_and_later_series_count_in_full(scrape):
    assert not scrape(requests((100, {}))).metrics(REQUEST_COUNT)

    aggregator = scrape(requests((100, {}), (6, {'response_code': '500'})))

    (metric,) = aggregator.metrics(REQUEST_COUNT)
    assert metric.value == 6
    assert 'http_status_code:500' in metric.tags


def test_proxy_restart(scrape):
    aggregator = scrape(requests((100, {})), requests((4, {})))

    aggregator.assert_metric(REQUEST_COUNT, value=4)


def test_totals_are_not_sent_after_an_ignored_connection_error(aggregator, dd_run_check, fake_http, fake_http_response):
    instance = {
        'istio_mesh_endpoint': ENDPOINT,
        'use_openmetrics': True,
        'collect_kubernetes_traffic': True,
        'kubernetes_traffic_pod_name': 'web-1',
        'ignore_connection_errors': True,
    }
    check = Istio(common.CHECK_NAME, {}, [instance])
    fake_http.register_response('GET', ENDPOINT, HTTPClientConnectionError('refused'))
    dd_run_check(check)
    aggregator.assert_service_check('kubernetes.traffic.up', Istio.CRITICAL, tags=BASE_TAGS)

    aggregator.reset()
    fake_http_response(ENDPOINT, requests((100, {})))
    dd_run_check(check)
    aggregator.assert_service_check('kubernetes.traffic.up', Istio.OK, tags=BASE_TAGS)
    aggregator.assert_metric(REQUEST_COUNT, count=0)

    fake_http_response(ENDPOINT, requests((104, {})))
    dd_run_check(check)
    aggregator.assert_metric(REQUEST_COUNT, value=4)


@pytest.mark.parametrize('collect_sizes', [True, False])
def test_distributions(scrape, collect_sizes):
    def payload(low, high):
        buckets = {'500': low, '1000': high, '+Inf': high}
        return histogram('istio_request_duration_milliseconds', buckets) + histogram('istio_request_bytes', buckets)

    aggregator = scrape(payload(1, 1), payload(3, 8), kubernetes_traffic_collect_sizes=collect_sizes)

    duration = 'kubernetes.traffic.request.duration'
    buckets = aggregator.histogram_bucket(duration)
    assert [(b.value, b.lower_bound, b.upper_bound, b.monotonic) for b in buckets] == [
        (2, 0, 0.5, False),
        (5, 0.5, 1, False),
    ]
    assert 'error_source:none' in buckets[0].tags
    assert not [tag for tag in buckets[0].tags if tag.startswith('http_status_code')]
    assert bool(aggregator.histogram_bucket('kubernetes.traffic.request.size')) is collect_sizes


def test_series_limit(scrape):
    codes = ('200', '404', '500')
    payloads = [requests(*((value, {'response_code': code}) for code in codes)) for value in (1, 2, 3)]

    aggregator = scrape(*payloads, kubernetes_traffic_max_series=2)

    assert len(aggregator.metrics(REQUEST_COUNT)) == 2
    aggregator.assert_metric('kubernetes.traffic.series_overflow', value=1, tags=BASE_TAGS)


def test_collapse_client(scrape):
    first = [(1, {'reporter': 'destination'}), (1, {'reporter': 'destination', 'source_workload': 'cron'}), (1, {})]
    second = [(value + 1, labels) for value, labels in first]

    aggregator = scrape(requests(*first), requests(*second), kubernetes_traffic_collapse_client=True)

    by_reporter = {
        next(tag for tag in metric.tags if tag.startswith('reporter:')): (
            metric.value,
            any(tag.startswith('client_') for tag in metric.tags),
        )
        for metric in aggregator.metrics(REQUEST_COUNT)
    }
    assert by_reporter == {'reporter:server': (2, False), 'reporter:client': (1, True)}


def test_owner_learned_after_the_first_scrape(scrape):
    scrape(requests((1, {})), requests((2, {})), kubernetes_traffic_pod_uid=POD_UID)
    tagger.set_tags({f'kubernetes_pod_uid://{POD_UID}': ['kube_stateful_set:web']})

    assert 'client_workload_kind:statefulset' in submitted_tags(scrape(requests((3, {}))))


def test_metrics_excluded_from_istio_are_still_collected(scrape):
    aggregator = scrape(requests((1, {})), requests((5, {})), exclude_metrics=['istio_requests'])

    aggregator.assert_metric('istio.mesh.request.count', count=0)
    aggregator.assert_metric(REQUEST_COUNT, value=4)


def test_metadata(scrape):
    names = ('connections_opened', 'connections_closed', 'sent_bytes', 'received_bytes')

    def payload(value):
        return requests((value, {})) + ''.join(
            f'# TYPE istio_tcp_{name}_total counter\n' + series(f'istio_tcp_{name}_total', value) for name in names
        )

    aggregator = scrape(payload(1), payload(2))

    for name in names:
        aggregator.assert_metric(f'kubernetes.traffic.tcp.{name}', value=1)
    aggregator.assert_metrics_using_metadata(get_metadata_metrics(), check_submission_type=True)


@pytest.mark.parametrize(
    'options, message',
    [
        ({'istio_mesh_endpoint': ENDPOINT}, '`kubernetes_traffic_pod_name` is required'),
        (
            {'ztunnel_endpoint': ENDPOINT, 'waypoint_endpoint': f'{ENDPOINT}/2', 'kubernetes_traffic_pod_name': 'a'},
            'in separate instances',
        ),
    ],
)
def test_invalid_configuration(dd_run_check, options, message):
    check = Istio(common.CHECK_NAME, {}, [{'use_openmetrics': True, 'collect_kubernetes_traffic': True, **options}])

    with pytest.raises(Exception, match=message):
        dd_run_check(check)
