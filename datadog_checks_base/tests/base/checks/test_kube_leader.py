# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
from datetime import datetime, timedelta, timezone

import pytest

from datadog_checks.base import AgentCheck, KubeLeaderElectionBaseCheck
from datadog_checks.base.checks.kube_leader import ElectionRecordAnnotation, ElectionRecordLease
from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.base.utils import kube_client

RAW_VALID_RECORD = (
    '{"holderIdentity":"dd-cluster-agent-568f458dd6-kj6vt",'
    '"leaseDurationSeconds":60,'
    '"acquireTime":"2018-12-17T11:53:07Z",'
    '"renewTime":"2018-12-18T12:32:22Z",'
    '"leaderTransitions":7}'
)

LEASE_OBJECT = {
    'apiVersion': 'coordination.k8s.io/v1',
    'kind': 'Lease',
    'spec': {
        'acquireTime': '2021-02-04T08:23:33Z',
        'holderIdentity': 'ip-172-20-76-27_fa8a18f2-9c8a-42e8-99ff-2e759d623d0e',
        'leaseDurationSeconds': 15,
        'leaseTransitions': 42,
        'renewTime': '2021-02-04T15:51:10Z',
    },
}

SERVER = 'https://127.0.0.1:1'
ENDPOINTS_URL = f'{SERVER}/api/v1/namespaces/myns/endpoints/thisrecord'
CONFIGMAP_URL = f'{SERVER}/api/v1/namespaces/myns/configmaps/thisrecord'
LEASE_URL = f'{SERVER}/apis/coordination.k8s.io/v1/namespaces/myns/leases/thisrecord'

EP_INSTANCE = {
    "namespace": "base",
    "record_kind": "endpoints",
    "record_name": "thisrecord",
    "record_namespace": "myns",
    "tags": ["custom:tag"],
}

EP_TAGS = ["record_kind:endpoints", "record_name:thisrecord", "record_namespace:myns", "custom:tag"]

CM_INSTANCE = {
    "namespace": "base",
    "record_kind": "configmap",
    "record_name": "thisrecord",
    "record_namespace": "myns",
    "tags": ["custom:tag"],
}

CM_TAGS = ["record_kind:configmap", "record_name:thisrecord", "record_namespace:myns", "custom:tag"]


@pytest.fixture
def api(fake_http, mocker, tmp_path):
    kubeconfig = tmp_path / 'config'
    kubeconfig.write_text(
        json.dumps(
            {
                'current-context': 'local',
                'contexts': [{'name': 'local', 'context': {'cluster': 'local', 'user': 'reader'}}],
                'clusters': [{'name': 'local', 'cluster': {'server': SERVER}}],
                'users': [{'name': 'reader', 'user': {'token': 'file-token'}}],
            }
        )
    )
    mocker.patch(
        'datadog_checks.base.checks.kube_leader.mixins.datadog_agent.get_config',
        side_effect=lambda key: str(kubeconfig) if key == 'kubernetes_kubeconfig_path' else None,
    )
    mocker.patch.object(kube_client, 'create_http_client', return_value=fake_http)
    return fake_http


def make_record(holder=None, duration=None, transitions=None, acquire=None, renew=None):
    def format_time(date_time):
        if isinstance(date_time, str):
            return date_time
        return date_time.isoformat()

    record = {}
    if holder:
        record["holderIdentity"] = holder
    if duration:
        record["leaseDurationSeconds"] = duration
    if transitions:
        record["leaderTransitions"] = transitions
    if acquire:
        record["acquireTime"] = format_time(acquire)
    if renew:
        record["renewTime"] = format_time(renew)

    return json.dumps(record)


def annotation_object(record: str | None = None) -> dict:
    annotations = {'control-plane.alpha.kubernetes.io/leader': record} if record else {}
    return {'metadata': {'annotations': annotations}}


class TestElectionRecord:
    def test_parse_annotation(self):
        record = ElectionRecordAnnotation("endpoints", RAW_VALID_RECORD)

        valid, reason = record.validate()
        assert valid is True
        assert reason is None

        assert record.leader_name == "dd-cluster-agent-568f458dd6-kj6vt"
        assert record.lease_duration == 60
        assert record.transitions == 7
        assert record.renew_time > record.acquire_time
        assert record.seconds_until_renew < 0
        assert record.summary == (
            "Leader: dd-cluster-agent-568f458dd6-kj6vt "
            "since 2018-12-17 11:53:07+00:00, "
            "next renew 2018-12-18 12:32:22+00:00"
        )

    def test_parse_lease(self):
        record = ElectionRecordLease(LEASE_OBJECT)

        valid, reason = record.validate()
        assert valid is True
        assert reason is None

        assert record.leader_name == "ip-172-20-76-27_fa8a18f2-9c8a-42e8-99ff-2e759d623d0e"
        assert record.lease_duration == 15
        assert record.transitions == 42
        assert record.renew_time > record.acquire_time
        assert record.seconds_until_renew < 0
        assert record.summary == (
            "Leader: ip-172-20-76-27_fa8a18f2-9c8a-42e8-99ff-2e759d623d0e "
            "since 2021-02-04 08:23:33+00:00, "
            "next renew 2021-02-04 15:51:10+00:00"
        )

    @pytest.mark.parametrize(
        'timestamp,expected',
        [
            ('2021-02-04T15:51:10.123456Z', datetime(2021, 2, 4, 15, 51, 10, 123456, tzinfo=timezone.utc)),
            ('2021-02-04T15:51:10', datetime(2021, 2, 4, 15, 51, 10, tzinfo=timezone.utc)),
            ('2021-02-04t15:51:10z', datetime(2021, 2, 4, 15, 51, 10, tzinfo=timezone.utc)),
            ('2021-02-04 15:51:10Z', datetime(2021, 2, 4, 15, 51, 10, tzinfo=timezone.utc)),
            ('2021-02-04T15:51:10+05:30', datetime(2021, 2, 4, 10, 21, 10, tzinfo=timezone.utc)),
        ],
    )
    def test_parse_lease_renew_time(self, timestamp, expected):
        lease = {**LEASE_OBJECT, 'spec': {**LEASE_OBJECT['spec'], 'renewTime': timestamp}}

        assert ElectionRecordLease(lease).renew_time == expected

    @pytest.mark.parametrize(
        'timestamp',
        ['2021-02-04', '2021-02-04T155110Z', '2021-02-04T15:51:10Z trailing', '2021-02-04X15:51:10Z'],
    )
    def test_annotation_rejects_malformed_renew_time(self, timestamp):
        raw = make_record(holder='me', duration=30, acquire='2021-02-04T15:50:00Z', renew=timestamp)

        assert ElectionRecordAnnotation('endpoints', raw).validate() == (
            False,
            'Invalid record: bad format for renewTime field',
        )

    def test_validation(self):
        cases = {
            make_record(): "Invalid record: no current leader recorded",
            make_record(holder="me"): "Invalid record: no lease duration set",
            make_record(holder="me", duration=30): "Invalid record: no renew time set",
            make_record(
                holder="me", duration=30, renew="2018-12-18T12:32:22Z"
            ): "Invalid record: no acquire time recorded",
            make_record(
                holder="me", duration=30, renew=datetime.now(timezone.utc), acquire="2018-12-18T12:32:22Z"
            ): None,
            make_record(
                holder="me", duration=30, renew="invalid", acquire="2018-12-18T12:32:22Z"
            ): "Invalid record: bad format for renewTime field",
            make_record(
                holder="me", duration=30, renew="2018-12-18T12:32:22Z", acquire="0000-12-18T12:32:22Z"
            ): "Invalid record: bad format for acquireTime field",
        }

        for raw, expected_reason in cases.items():
            valid, reason = ElectionRecordAnnotation("endpoints", raw).validate()
            assert reason == expected_reason
            if expected_reason is None:
                assert valid is True
            else:
                assert valid is False

    def test_seconds_until_renew(self):
        raw = make_record(
            holder="me",
            duration=30,
            acquire="2018-12-18T12:32:22Z",
            renew=datetime.now(timezone.utc) + timedelta(seconds=20),
        )

        record = ElectionRecordAnnotation("endpoints", raw)
        assert record.seconds_until_renew > 19
        assert record.seconds_until_renew < 21

        raw = make_record(
            holder="me",
            duration=30,
            acquire="2018-12-18T12:32:22Z",
            renew=datetime.now(timezone.utc) - timedelta(seconds=5),
        )

        record = ElectionRecordAnnotation("endpoints", raw)
        assert record.seconds_until_renew > -6
        assert record.seconds_until_renew < -4


class TestBaseCheck:
    @pytest.mark.parametrize(
        'instance,url,tags', [(EP_INSTANCE, ENDPOINTS_URL, EP_TAGS), (CM_INSTANCE, CONFIGMAP_URL, CM_TAGS)]
    )
    def test_annotation_read(self, aggregator, api, instance, url, tags):
        api.register_response('GET', url, FakeHTTPResponse(json_result=annotation_object(RAW_VALID_RECORD)))
        c = KubeLeaderElectionBaseCheck()
        c.check(instance)

        assert c.get_warnings() == []
        (request,) = api.requests
        assert request.options['timeout'] == 30
        assert request.options['headers']['Authorization'] == 'Bearer file-token'
        aggregator.assert_metric("base.leader_election.transitions", value=7, tags=tags)
        aggregator.assert_metric("base.leader_election.lease_duration", value=60, tags=tags)
        aggregator.assert_service_check("base.leader_election.status", status=AgentCheck.CRITICAL, tags=tags)
        aggregator.assert_all_metrics_covered()

    def test_auto_prefers_lease(self, aggregator, api):
        api.register_response('GET', LEASE_URL, FakeHTTPResponse(json_result=LEASE_OBJECT))
        c = KubeLeaderElectionBaseCheck()
        c.check({**EP_INSTANCE, 'record_kind': 'auto'})

        assert c.get_warnings() == []
        assert [request.url for request in api.requests] == [LEASE_URL]
        tags = ['record_kind:lease', *EP_TAGS[1:]]
        aggregator.assert_metric('base.leader_election.transitions', value=42, tags=tags)
        aggregator.assert_metric('base.leader_election.lease_duration', value=15, tags=tags)
        aggregator.assert_service_check('base.leader_election.status', status=AgentCheck.CRITICAL, tags=tags)
        aggregator.assert_all_metrics_covered()

    @pytest.mark.parametrize('status', [403, 404])
    def test_auto_falls_back_to_endpoints_in_cluster(
        self, aggregator, fake_http, tmp_path, monkeypatch, mocker, status
    ):
        mocker.patch('datadog_checks.base.checks.kube_leader.mixins.datadog_agent.get_config', return_value=None)
        mocker.patch.object(kube_client, 'create_http_client', return_value=fake_http)
        monkeypatch.setattr(kube_client, 'SERVICE_ACCOUNT_DIR', tmp_path)
        monkeypatch.setenv('KUBERNETES_SERVICE_HOST', '127.0.0.1')
        monkeypatch.setenv('KUBERNETES_SERVICE_PORT', '1')
        (tmp_path / 'token').write_text('mounted-token')
        (tmp_path / 'ca.crt').write_text('test-ca')
        fake_http.register_response('GET', LEASE_URL, FakeHTTPResponse(status_code=status))
        fake_http.register_response(
            'GET', ENDPOINTS_URL, FakeHTTPResponse(json_result=annotation_object(RAW_VALID_RECORD))
        )
        c = KubeLeaderElectionBaseCheck()
        c.check({**EP_INSTANCE, 'record_kind': 'auto'})

        assert c.get_warnings() == []
        assert [request.url for request in fake_http.requests] == [LEASE_URL, ENDPOINTS_URL]
        assert all(
            request.options['headers']['Authorization'] == 'Bearer mounted-token' for request in fake_http.requests
        )
        aggregator.assert_service_check('base.leader_election.status', status=AgentCheck.CRITICAL, tags=EP_TAGS)

    def test_empty_configmap(self, aggregator, api):
        api.register_response('GET', CONFIGMAP_URL, FakeHTTPResponse(json_result=annotation_object()))
        c = KubeLeaderElectionBaseCheck()
        c.check(CM_INSTANCE)

        assert len(c.get_warnings()) == 1
        aggregator.assert_all_metrics_covered()

    def test_ok_configmap(self, aggregator, api):
        record = make_record(holder='me', duration=30, renew=datetime.now(timezone.utc), acquire='2018-12-18T12:32:22Z')
        api.register_response('GET', CONFIGMAP_URL, FakeHTTPResponse(json_result=annotation_object(record)))
        c = KubeLeaderElectionBaseCheck()
        c.check(CM_INSTANCE)

        assert c.get_warnings() == []
        aggregator.assert_metric("base.leader_election.transitions", value=0, tags=CM_TAGS)
        aggregator.assert_metric("base.leader_election.lease_duration", value=30, tags=CM_TAGS)
        aggregator.assert_service_check("base.leader_election.status", status=AgentCheck.OK, tags=CM_TAGS)
        aggregator.assert_all_metrics_covered()

    def test_invalid_configmap(self, aggregator, api):
        api.register_response(
            'GET', CONFIGMAP_URL, FakeHTTPResponse(json_result=annotation_object(make_record(holder='me')))
        )
        c = KubeLeaderElectionBaseCheck()
        c.check(CM_INSTANCE)

        assert c.get_warnings() == []
        aggregator.assert_service_check("base.leader_election.status", status=AgentCheck.CRITICAL, tags=CM_TAGS)
        aggregator.assert_all_metrics_covered()
