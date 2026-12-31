# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import errno
import os
import struct

import mock
import pytest

from datadog_checks.base.errors import SkipInstanceError
from datadog_checks.base.stubs import datadog_agent
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.infiniband import InfinibandCheck
from datadog_checks.infiniband.port_capabilities import (
    ETHTOOL_LINK_SETTINGS_HEADER_FMT,
    ETHTOOL_LINK_SETTINGS_HEADER_SIZE,
    IB_MAD_SIZE,
    IB_MGMT_METHOD_GET_RESP,
    IB_USER_MAD_HDR_FMT,
    IB_USER_MAD_REGISTER_AGENT2,
    IB_USER_MAD_UNREGISTER_AGENT,
    UMAD_TIMEOUT_MS,
    TransientLookupError,
    _find_umad_device,
    decode_ethtool_supported_modes,
    parse_portinfo_payload,
    query_ethtool_capabilities,
    query_port_max_capabilities,
    query_umad_portinfo_capabilities,
)

from . import conftest
from .common import (
    MOCK_DEVICE,
    MOCK_IB_COUNTER_DATA,
    MOCK_IB_UNSCALED_COUNTER_DATA,
    MOCK_PHY_ETHTOOL_STATS,
    MOCK_PORT,
    MOCK_RDMA_COUNTER_DATA,
    MOCK_STATUS_DATA,
)
from .conftest import _get_directory_contents, _is_valid_directory

# Loaded at import time: the mock_fs fixture patches open(), which would hide metadata.csv.
METADATA_METRICS = get_metadata_metrics()


def _assert_metrics(aggregator, metrics, metric_prefix, tags, count=1, m_type='gauge'):
    for counter, value in metrics.items():
        if m_type in {'gauge', 'both'}:
            aggregator.assert_metric(
                f'{metric_prefix}.{counter}',
                metric_type=aggregator.GAUGE,
                value=int(value),
                tags=tags,
                count=count,
            )

        if m_type in {'monotonic_count', 'both'}:
            aggregator.assert_metric(
                f'{metric_prefix}.{counter}.count',
                metric_type=aggregator.MONOTONIC_COUNT,
                value=int(value),
                tags=tags,
                count=1,
            )


def _base_tags():
    return [
        'device:' + MOCK_DEVICE,
        'port:' + MOCK_PORT,
        'link_layer:infiniband',
        'netdev:ens5f0',
        'gid_type:roce_v2',
        'firmware_version:16.35.4030',
        'hca_type:mt4129',
        'board_id:mt_0000000438',
        'node_type:ca',
        'custom:tag',
    ]


def test_check(aggregator, instance, mock_fs):
    check = InfinibandCheck('infiniband', {}, [instance])
    check.check({})

    tags = _base_tags()

    _assert_metrics(aggregator, MOCK_IB_UNSCALED_COUNTER_DATA, 'infiniband', tags)
    _assert_metrics(aggregator, MOCK_RDMA_COUNTER_DATA, 'infiniband.rdma', tags)
    aggregator.assert_metric(
        'infiniband.port.rate',
        metric_type=aggregator.GAUGE,
        value=100_000_000_000,
        tags=tags,
        count=1,
    )
    # The width in the rate file's parenthetical ("100 Gb/sec (4X EDR)") is the
    # negotiated lane count, so the check reports it without any configuration.
    aggregator.assert_metric(
        'infiniband.port.width.current',
        metric_type=aggregator.GAUGE,
        value=4,
        tags=tags,
        count=1,
    )

    # When port max capabilities cannot be queried (e.g., an SR-IOV VF without SMI
    # or ethtool supported modes), no maxima or degraded flag are emitted.
    for metric in ('infiniband.port.width.max', 'infiniband.port.rate.max', 'infiniband.port.degraded'):
        aggregator.assert_metric(metric, count=0)

    # Status tags are normalized (lowercased, non-alphanumerics to underscores), so
    # "4: ACTIVE" yields port_state:active and "5: LinkUp" yields port_phys_state:linkup.
    for status_name, expected_state in (('state', 'active'), ('phys_state', 'linkup')):
        value = int(MOCK_STATUS_DATA[status_name].split(':', 1)[0].strip())

        expected_tags = tags + [f'port_{status_name}:{expected_state}']
        aggregator.assert_metric(
            f'infiniband.port_{status_name}',
            metric_type=aggregator.GAUGE,
            value=value,
            tags=expected_tags,
            count=1,
        )


@pytest.mark.parametrize(
    "collection_type,m_type,count",
    [
        ('gauge', 'gauge', 1),
        ('monotonic_count', 'monotonic_count', 0),
        ('both', 'both', 1),
    ],
    ids=[
        'gauge collection_type',
        'monotonic_count collection_type',
        'both collection_type',
    ],
)
def test_collection_types(aggregator, mock_fs, collection_type, m_type, count):
    # Test different collection_type parameters
    instance = {'tags': ['custom:tag'], 'collection_type': collection_type}

    check = InfinibandCheck('infiniband', {}, [instance])
    check.check({})

    tags = _base_tags()

    _assert_metrics(aggregator, MOCK_IB_UNSCALED_COUNTER_DATA, 'infiniband', tags, count=count, m_type=m_type)
    _assert_metrics(aggregator, MOCK_RDMA_COUNTER_DATA, 'infiniband.rdma', tags, count=count, m_type=m_type)
    aggregator.assert_metric(
        'infiniband.port.rate',
        metric_type=aggregator.GAUGE,
        value=100_000_000_000,
        tags=tags,
        count=1,
    )


def test_exclude_devices(aggregator, mock_fs):
    # Test exclude_devices parameter
    instance = {
        'exclude_devices': [MOCK_DEVICE],
        'tags': ['custom:tag'],
    }

    check = InfinibandCheck('infiniband', {}, [instance])
    check.check({})

    _assert_metrics(aggregator, MOCK_IB_COUNTER_DATA, 'infiniband', [], count=0)
    _assert_metrics(aggregator, MOCK_RDMA_COUNTER_DATA, 'infiniband.rdma', [], count=0)


def test_exclude_counters(aggregator, mock_fs):
    # Test exclude_counters parameter
    excluded_counter = next(iter(MOCK_IB_COUNTER_DATA.keys()))
    instance = {
        'exclude_counters': [excluded_counter],
        'tags': ['custom:tag'],
    }

    check = InfinibandCheck('infiniband', {}, [instance])
    check.check({})

    aggregator.assert_metric(f'infiniband.{excluded_counter}', count=0)


def test_collection_type_invalid():
    # Test invalid collection_type parameter
    instance = {'tags': ['custom:tag'], 'collection_type': 'invalid'}

    with pytest.raises(Exception, match="collection_type must be one of: 'gauge', 'monotonic_count', 'both'"):
        InfinibandCheck('infiniband', {}, [instance])


# A 4X NDR port that came up at 2X: the case where a 400 Gb/sec link negotiates
# 200 Gb/sec, which sysfs reports as "200 Gb/sec (2X NDR)".
DEGRADED_RATE_DATA = '200 Gb/sec (2X NDR)'
FULL_RATE_DATA = '400 Gb/sec (4X NDR)'


def _make_portinfo_payload(
    width_mask: int, speed_mask: int, speed_ext_mask: int = 0, speed_ext2_mask: int = 0
) -> bytes:
    buf = bytearray(64)
    buf[30] = width_mask
    buf[32] = (speed_mask & 0x0F) << 4
    buf[56] = (speed_ext2_mask & 0x03) << 3
    buf[62] = speed_ext_mask & 0x0F
    return bytes(buf)


def _assert_link_metrics(aggregator, metrics, tags):
    for metric, value in metrics.items():
        aggregator.assert_metric(
            metric,
            metric_type=aggregator.GAUGE,
            value=value,
            tags=tags,
            count=1,
        )


@pytest.mark.parametrize(
    "payload, expected_rate, expected_width",
    [
        (_make_portinfo_payload(0x13, 0x07, 0x0F, 0x00), 400_000_000_000, 4),  # 1X/2X/4X + NDR
        (_make_portinfo_payload(0x03, 0x07, 0x03, 0x00), 100_000_000_000, 4),  # 1X/4X + EDR (effective 25G/lane)
        (_make_portinfo_payload(0x13, 0x07, 0x0F, 0x01), 800_000_000_000, 4),  # 1X/2X/4X + XDR
        (b"", None, None),
    ],
    ids=['4X NDR PortInfo', '4X EDR PortInfo', '4X XDR PortInfo', 'short payload'],
)
def test_parse_portinfo_payload(payload, expected_rate, expected_width):
    # PortInfo MAD speed bitmasks decode to kernel effective per-lane rates
    # (25/50/100/200 Gb/sec for EDR/HDR/NDR/XDR) so port.rate.max matches port.rate.
    rate_max, width_max = parse_portinfo_payload(payload)
    assert rate_max == expected_rate
    assert width_max == expected_width


@pytest.mark.parametrize(
    "bits, expected_rate, expected_width",
    [
        ([38, 66, 89], 400_000_000_000, 4),  # 100G CR4, 200G CR4, 400G CR4
        ([59, 84], 200_000_000_000, 2),  # 100G CR2, 200G CR2
        ([84, 38], 200_000_000_000, 2),  # 200G CR2 (2 lanes) beats 100G CR4 (4 lanes)
        ([93], 800_000_000_000, 8),  # 800G CR8
        ([], None, None),
    ],
    ids=[
        '400G 4-lane RoCE',
        '200G 2-lane RoCE',
        'max width tied to fastest mode',
        '800G 8-lane RoCE',
        'no supported modes',
    ],
)
def test_decode_ethtool_supported_modes(bits, expected_rate, expected_width):
    # Link modes are explicit (speed, lane count) combinations, so a slower but
    # wider legacy mode must not widen the reported max: a port that supports
    # 200G at 2 lanes and 100G at 4 lanes has width.max 2, or a full-speed 2-lane
    # link would be flagged degraded.
    words = [0, 0, 0, 0]
    for bit in bits:
        words[bit // 32] |= 1 << (bit % 32)
    assert decode_ethtool_supported_modes(words) == (expected_rate, expected_width)


def test_query_ethtool_capabilities_handshake():
    # Exercises the two-step ETHTOOL_GLINKSETTINGS ioctl packing/unpacking (including
    # native pointer packing in struct ifreq, which fails if '=P' is used).
    import ctypes

    def fake_ioctl(_fd, _req, ifr):
        ptr = struct.unpack_from("P", ifr, 16)[0]
        hdr = ctypes.string_at(ptr, ETHTOOL_LINK_SETTINGS_HEADER_SIZE)
        fields = list(struct.unpack(ETHTOOL_LINK_SETTINGS_HEADER_FMT, hdr))
        if fields[9] == 0:
            fields[9] = -4  # 4 u32 words (128 bits)
            packed = struct.pack(ETHTOOL_LINK_SETTINGS_HEADER_FMT, *fields)
            ctypes.memmove(ptr, packed, len(packed))
        else:
            # Set bit 89 (400000baseCR4) in word 2
            words = [0, 0, 1 << (89 - 64), 0]
            packed = struct.pack("=4I", *words)
            ctypes.memmove(ptr + ETHTOOL_LINK_SETTINGS_HEADER_SIZE, packed, len(packed))
        return 0

    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch('datadog_checks.infiniband.port_capabilities.fcntl') as mock_fcntl,
    ):
        mock_fcntl.ioctl.side_effect = fake_ioctl
        assert query_ethtool_capabilities('ens5f0') == (400_000_000_000.0, 4)


def test_find_umad_device(tmp_path):
    # The umad class directory is resolved under the sysfs root the check uses,
    # so a containerized Agent reading /host/sys/class/infiniband finds umads
    # under /host/sys/class/infiniband_mad instead of the container's own view.
    umad0 = tmp_path / "infiniband_mad" / "umad0"
    umad0.mkdir(parents=True)
    (umad0 / "ibdev").write_text("mlx5_0\n")
    (umad0 / "port").write_text("1\n")

    assert _find_umad_device("mlx5_0", "1", str(tmp_path)) == "/dev/infiniband/umad0"
    assert _find_umad_device("mlx5_1", "1", str(tmp_path)) is None


def _umad_response(mad_method: int, mad_status: int, payload: bytes) -> bytes:
    mad = bytearray(IB_MAD_SIZE)
    mad[3] = mad_method
    struct.pack_into("!H", mad, 4, mad_status)
    mad[64 : 64 + len(payload)] = payload
    hdr = struct.pack(
        IB_USER_MAD_HDR_FMT,
        42,  # agent id
        0,  # status
        UMAD_TIMEOUT_MS,
        0,  # retries
        IB_MAD_SIZE,
        b"\x00\x00\x00\x00",  # qpn 0 (SMI)
        b"\x00\x00\x00\x00",  # qkey
        b"\xff\xff",
        0,
        0,
        0,
        0,
        0,
        0,
        b"\x00" * 16,
        b"\x00\x00\x00\x00",
        0,  # pkey_index
        b"\x00" * 6,
    )
    return hdr + bytes(mad)


@pytest.mark.parametrize(
    "mad_method, mad_status, expected",
    [
        (IB_MGMT_METHOD_GET_RESP, 0x0000, (400_000_000_000.0, 4)),
        (IB_MGMT_METHOD_GET_RESP, 0x8002, (None, None)),  # error bits beyond the direction bit
        (0x01, 0x0000, (None, None)),  # not a SubnGetResp
    ],
    ids=['valid PortInfo response', 'MAD error status rejected', 'unexpected method rejected'],
)
def test_query_umad_portinfo_capabilities(mad_method, mad_status, expected):
    # The umad header status only covers kernel transport; a delivered MAD can
    # still be an error response. The MAD method and status must be checked
    # before decoding the PortInfo payload, and the agent unregistered either way.
    payload = _make_portinfo_payload(0x13, 0x07, 0x0F)  # 1X/2X/4X + NDR
    response = _umad_response(mad_method, mad_status, payload)
    ioctls = []

    def fake_ioctl(_fd, request, buf=None):
        ioctls.append(request)
        if request == IB_USER_MAD_REGISTER_AGENT2:
            struct.pack_into("=I", buf, 0, 42)  # agent id assigned by the kernel
        return 0

    poller = mock.MagicMock()
    poller.poll.return_value = [(1050, 1)]

    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch('datadog_checks.infiniband.port_capabilities.fcntl') as mock_fcntl,
        mock.patch('datadog_checks.infiniband.port_capabilities.os.open', return_value=1050),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.write', return_value=len(response)),
        mock.patch('datadog_checks.infiniband.port_capabilities.select.poll', return_value=poller),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.read', return_value=response),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.close') as mock_close,
        mock.patch(
            'datadog_checks.infiniband.port_capabilities._find_umad_device', return_value='/dev/infiniband/umad0'
        ),
    ):
        mock_fcntl.ioctl.side_effect = fake_ioctl
        assert query_umad_portinfo_capabilities('mlx5_0', '1') == expected

    assert IB_USER_MAD_UNREGISTER_AGENT in ioctls
    mock_close.assert_called_once_with(1050)


def test_query_umad_portinfo_capabilities_kernel_etimedout():
    # When the kernel queues a short ETIMEDOUT completion before poll() expires,
    # the transport status must be inspected before payload length and treated
    # as transient so backoff applies instead of caching a permanent miss.
    hdr = struct.pack(
        IB_USER_MAD_HDR_FMT,
        42,
        errno.ETIMEDOUT,
        UMAD_TIMEOUT_MS,
        0,
        0,
        b"\x00\x00\x00\x00",
        b"\x00\x00\x00\x00",
        b"\xff\xff",
        0,
        0,
        0,
        0,
        0,
        0,
        b"\x00" * 16,
        b"\x00\x00\x00\x00",
        0,
        b"\x00" * 6,
    )
    poller = mock.MagicMock()
    poller.poll.return_value = [(7, 1)]

    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch('datadog_checks.infiniband.port_capabilities.fcntl'),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.open', return_value=7),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.write'),
        mock.patch('datadog_checks.infiniband.port_capabilities.select.poll', return_value=poller),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.read', return_value=hdr),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.close'),
        mock.patch(
            'datadog_checks.infiniband.port_capabilities._find_umad_device', return_value='/dev/infiniband/umad0'
        ),
    ):
        with pytest.raises(TransientLookupError):
            query_umad_portinfo_capabilities('mlx5_0', '1')


@pytest.mark.parametrize(
    "open_error, transient",
    [
        (OSError(errno.EACCES, 'Permission denied'), False),
        (OSError(errno.ENODEV, 'No such device'), True),
    ],
    ids=['root-only umad node is permanent', 'umad node not there yet is transient'],
)
def test_query_umad_portinfo_capabilities_open_errors(open_error, transient):
    # umad nodes are root-only by default, which no later run will change, while a
    # node that is not there yet (ib_umad still registering) is worth retrying.
    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch(
            'datadog_checks.infiniband.port_capabilities._find_umad_device', return_value='/dev/infiniband/umad0'
        ),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.open', side_effect=open_error),
    ):
        if transient:
            with pytest.raises(TransientLookupError):
                query_umad_portinfo_capabilities('mlx5_0', '1')
        else:
            assert query_umad_portinfo_capabilities('mlx5_0', '1') == (None, None)


def test_query_umad_portinfo_capabilities_transient_without_umad_or_response():
    # ib_umad registers its devices after the RDMA driver, and a busy SMA may not
    # answer in time: both may succeed on a later run, unlike a port without SMI,
    # which rejects the send with EINVAL right away.
    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch('datadog_checks.infiniband.port_capabilities._find_umad_device', return_value=None),
    ):
        with pytest.raises(TransientLookupError):
            query_umad_portinfo_capabilities('mlx5_0', '1')

    poller = mock.MagicMock()
    poller.poll.return_value = []

    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch('datadog_checks.infiniband.port_capabilities.fcntl'),
        mock.patch(
            'datadog_checks.infiniband.port_capabilities._find_umad_device', return_value='/dev/infiniband/umad0'
        ),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.open', return_value=7),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.write'),
        mock.patch('datadog_checks.infiniband.port_capabilities.select.poll', return_value=poller),
        mock.patch('datadog_checks.infiniband.port_capabilities.os.close'),
    ):
        with pytest.raises(TransientLookupError):
            query_umad_portinfo_capabilities('mlx5_0', '1')


def test_query_ethtool_capabilities_skips_mismatched_netns(tmp_path):
    # A containerized Agent reading host sysfs (/host/sys/class) must not query
    # an unrelated container netdev that happens to share the same name.
    host_net = tmp_path / "net" / "eth0"
    host_net.mkdir(parents=True)
    (host_net / "ifindex").write_text("42\n")
    (host_net / "address").write_text("aa:bb:cc:dd:ee:ff\n")

    def fake_read(path):
        if path.startswith("/sys/class/net/"):
            return "2" if path.endswith("ifindex") else "11:22:33:44:55:66"
        return open(path).read().strip()

    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch('datadog_checks.infiniband.port_capabilities.fcntl') as mock_fcntl,
        mock.patch('datadog_checks.infiniband.port_capabilities._read_sysfs_text', side_effect=fake_read),
    ):
        assert query_ethtool_capabilities('eth0', str(tmp_path)) == (None, None)
        mock_fcntl.ioctl.assert_not_called()


def test_query_ethtool_capabilities_standalone_sysfs_mount(tmp_path):
    # Without a sibling net/ directory, verify identity through the RDMA device's
    # own device/net/<netdev> directory; if that is also absent, fail closed.
    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch('datadog_checks.infiniband.port_capabilities.fcntl') as mock_fcntl,
    ):
        assert query_ethtool_capabilities('ens5f0', str(tmp_path), 'mlx5_0') == (None, None)
        mock_fcntl.ioctl.assert_not_called()

    dev_net = tmp_path / "infiniband" / "mlx5_0" / "device" / "net" / "ens5f0"
    dev_net.mkdir(parents=True)
    (dev_net / "ifindex").write_text("7\n")
    (dev_net / "address").write_text("aa:bb:cc:dd:ee:ff\n")

    def fake_read(path):
        if path.startswith("/sys/class/net/"):
            return "7" if path.endswith("ifindex") else "aa:bb:cc:dd:ee:ff"
        return open(path).read().strip()

    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.sys.platform', 'linux'),
        mock.patch('datadog_checks.infiniband.port_capabilities.fcntl') as mock_fcntl,
        mock.patch('datadog_checks.infiniband.port_capabilities._read_sysfs_text', side_effect=fake_read),
    ):
        mock_fcntl.ioctl.side_effect = OSError(errno.EOPNOTSUPP, 'Operation not supported')
        assert query_ethtool_capabilities('ens5f0', str(tmp_path), 'mlx5_0') == (None, None)
        mock_fcntl.ioctl.assert_called_once()


@pytest.mark.parametrize(
    "link_layer, netdev, umad, ethtool, expected",
    [
        # A RoCE port whose netdev is not bound yet has nothing to query.
        ('ethernet', None, None, None, TransientLookupError),
        # One source that may succeed later keeps the port retryable.
        ('infiniband', 'ibp170s0', TransientLookupError, (None, None), TransientLookupError),
        # Every source failed for good: the miss can be cached.
        ('infiniband', 'ibp170s0', (None, None), (None, None), (None, None)),
        # A successful source wins over another that may succeed later.
        ('infiniband', 'ibp170s0', TransientLookupError, (400e9, 4), (400e9, 4)),
    ],
    ids=[
        'roce port without netdev',
        'transient umad and permanent ethtool',
        'all sources permanent',
        'ethtool succeeds after transient umad',
    ],
)
def test_query_port_max_capabilities_failure_classification(link_layer, netdev, umad, ethtool, expected):
    def outcome(value):
        if value is TransientLookupError:
            return {'side_effect': TransientLookupError('not ready')}
        return {'return_value': value}

    with (
        mock.patch('datadog_checks.infiniband.port_capabilities.query_umad_portinfo_capabilities', **outcome(umad)),
        mock.patch('datadog_checks.infiniband.port_capabilities.query_ethtool_capabilities', **outcome(ethtool)),
    ):
        if expected is TransientLookupError:
            with pytest.raises(TransientLookupError):
                query_port_max_capabilities('mlx5_0', '1', link_layer, netdev)
        else:
            assert query_port_max_capabilities('mlx5_0', '1', link_layer, netdev) == expected


def test_transient_capability_lookup_retried_with_backoff(aggregator, instance, mock_fs):
    # A port whose capabilities are not readable yet (driver, umad or netdev still
    # appearing) must not stay without maxima until the Agent restarts, but must
    # not be retried on every run either.
    capabilities = mock.MagicMock(side_effect=[TransientLookupError('not ready'), (400e9, 4)])
    monotonic = mock.MagicMock(return_value=1000.0)

    with (
        mock.patch('datadog_checks.infiniband.check.query_port_max_capabilities', capabilities),
        mock.patch('datadog_checks.infiniband.check.time.monotonic', monotonic),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})
        aggregator.assert_metric('infiniband.port.width.max', count=0)

        # Within the backoff window the lookup is not attempted again.
        monotonic.return_value = 1059.0
        check.check({})
        assert capabilities.call_count == 1
        aggregator.assert_metric('infiniband.port.width.max', count=0)

        # After it, the lookup succeeds and the result is cached within the TTL.
        monotonic.return_value = 1060.0
        check.check({})
        monotonic.return_value = 2000.0
        check.check({})

    assert capabilities.call_count == 2
    aggregator.assert_metric('infiniband.port.width.max', value=4, count=2)


def test_cached_capabilities_refresh_after_ttl(aggregator, instance, mock_fs):
    # Replacing a transceiver can change supported link modes without changing
    # device/port names, so successful lookups refresh after the cache TTL.
    capabilities = mock.MagicMock(side_effect=[(200e9, 4), (400e9, 4)])
    monotonic = mock.MagicMock(return_value=100.0)

    with (
        mock.patch('datadog_checks.infiniband.check.query_port_max_capabilities', capabilities),
        mock.patch('datadog_checks.infiniband.check.time.monotonic', monotonic),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})
        monotonic.return_value = 100.0 + 3600.0
        check.check({})

    assert capabilities.call_count == 2
    aggregator.assert_metric('infiniband.port.rate.max', value=200e9, count=1)
    aggregator.assert_metric('infiniband.port.rate.max', value=400e9, count=1)


def test_cached_capabilities_preserved_on_failed_refresh(aggregator, instance, mock_fs):
    # If an hourly refresh temporarily returns (None, None) (e.g. mlx5 firmware
    # busy), keep the previous cached capabilities during the grace period and
    # retry; once the grace period passes, accept the permanent miss.
    capabilities = mock.MagicMock(side_effect=[(200e9, 4), (None, None), (None, None)])
    monotonic = mock.MagicMock(return_value=100.0)

    with (
        mock.patch('datadog_checks.infiniband.check.query_port_max_capabilities', capabilities),
        mock.patch('datadog_checks.infiniband.check.time.monotonic', monotonic),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

        # Within the grace period after TTL expiry: previous 200G capability is preserved.
        monotonic.return_value = 3700.0
        check.check({})
        aggregator.assert_metric('infiniband.port.rate.max', value=200e9, count=2)

        # Past the grace period (expires_at + TTL = 7300): permanent miss replaces stale entry.
        monotonic.return_value = 7300.0
        check.check({})

    assert capabilities.call_count == 3
    aggregator.assert_metric('infiniband.port.rate.max', value=200e9, count=2)


@pytest.mark.parametrize(
    "rate_data, max_caps",
    [
        # mlx5 reports a full-rate 50G CR2 RoCE link as "50 Gb/sec (1X HDR)" in RDMA sysfs.
        ('50 Gb/sec (1X HDR)', (50_000_000_000.0, 2)),
        # Port supports both 100G CR2 and CR4; running at 2X still hits full 100 Gb/s.
        ('100 Gb/sec (2X HDR)', (100_000_000_000.0, 4)),
    ],
    ids=['50G CR2 reported as 1X HDR', '100G 2X when 4X also supported'],
)
def test_full_rate_roce_link_not_flagged_degraded(aggregator, instance, mock_fs, rate_data, max_caps):
    orig_get_file = conftest._get_file_content

    def ethernet_file_content(filename):
        if filename.endswith('link_layer'):
            return 'Ethernet'
        return orig_get_file(filename)

    with (
        mock.patch.object(conftest, 'MOCK_RATE_DATA', rate_data),
        mock.patch.object(conftest, '_get_file_content', side_effect=ethernet_file_content),
        mock.patch('datadog_checks.infiniband.check.query_port_max_capabilities', return_value=max_caps),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    expected_tags = [t if t != 'link_layer:infiniband' else 'link_layer:ethernet' for t in _base_tags()]
    aggregator.assert_metric('infiniband.port.degraded', value=0, tags=expected_tags, count=1)


def test_transient_capability_backoff_doubles_up_to_max(instance, mock_fs):
    capabilities = mock.MagicMock(side_effect=TransientLookupError('not ready'))
    monotonic = mock.MagicMock(return_value=0.0)

    with (
        mock.patch('datadog_checks.infiniband.check.query_port_max_capabilities', capabilities),
        mock.patch('datadog_checks.infiniband.check.time.monotonic', monotonic),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        delays = []
        for _ in range(8):
            check.check({})
            ((next_attempt, delay),) = check._port_capabilities_retry.values()
            delays.append(delay)
            monotonic.return_value = next_attempt

    assert delays == [60, 120, 240, 480, 960, 1920, 3600, 3600]


def test_permanent_capability_miss_cached(instance, mock_fs):
    # Capabilities that can never be read (root-only umad, SR-IOV VF without SMI,
    # netdev without supported link modes) are looked up once, not on every run.
    capabilities = mock.MagicMock(return_value=(None, None))

    with mock.patch('datadog_checks.infiniband.check.query_port_max_capabilities', capabilities):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})
        check.check({})

    assert capabilities.call_count == 1


def test_ethtool_query_uses_raw_netdev_name(aggregator, instance, mock_fs):
    # Interface names can contain characters the netdev tag normalizes away (for
    # example upper case), and SIOCETHTOOL needs the real kernel interface name.
    capabilities = mock.MagicMock(return_value=(None, None))

    with (
        mock.patch.dict(conftest.MOCK_GID_ATTRS, {'0': {'netdev': 'Eth0', 'type': 'RoCE v2'}}),
        mock.patch('datadog_checks.infiniband.check.query_port_max_capabilities', capabilities),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    # query_port_max_capabilities(device, port, link_layer, netdev, sysfs_class_root)
    assert capabilities.call_args[0][3] == 'Eth0'


@pytest.mark.parametrize(
    "rate_data, expected_metrics",
    [
        (
            DEGRADED_RATE_DATA,
            {
                'infiniband.port.rate': 200_000_000_000,
                'infiniband.port.width.current': 2,
                'infiniband.port.width.max': 4,
                'infiniband.port.rate.max': 400_000_000_000,
                'infiniband.port.degraded': 1,
            },
        ),
        (
            FULL_RATE_DATA,
            {
                'infiniband.port.rate': 400_000_000_000,
                'infiniband.port.width.current': 4,
                'infiniband.port.width.max': 4,
                'infiniband.port.rate.max': 400_000_000_000,
                'infiniband.port.degraded': 0,
            },
        ),
    ],
    ids=['degraded port flagged', 'full-rate port not flagged'],
)
def test_degraded_port_flagged_against_discovered_capabilities(
    aggregator, instance, mock_fs, rate_data, expected_metrics
):
    with (
        mock.patch.object(conftest, 'MOCK_RATE_DATA', rate_data),
        mock.patch(
            'datadog_checks.infiniband.check.query_port_max_capabilities',
            return_value=(400_000_000_000.0, 4),
        ),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    _assert_link_metrics(aggregator, expected_metrics, _base_tags())


def test_down_port_not_flagged_as_degraded(aggregator, instance, mock_fs):
    # A link that is down reports fallback width and rate values, and being down
    # is already what the port_state monitor alerts on. The degraded flag must
    # stay 0 so it only signals an up link below its maximum supported bandwidth.
    with (
        mock.patch.object(conftest, 'MOCK_RATE_DATA', '2.5 Gb/sec (1X SDR)'),
        mock.patch.dict(MOCK_STATUS_DATA, {'state': '1: DOWN'}),
        mock.patch(
            'datadog_checks.infiniband.check.query_port_max_capabilities',
            return_value=(400_000_000_000.0, 4),
        ),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    _assert_link_metrics(
        aggregator,
        {
            'infiniband.port.width.current': 1,
            'infiniband.port.width.max': 4,
            'infiniband.port.rate.max': 400_000_000_000,
            'infiniband.port.degraded': 0,
        },
        _base_tags(),
    )


@pytest.mark.parametrize(
    "test_instance, expected_exception",
    [
        (
            {'infiniband_path': '/nonexistent/path'},
            Exception,
        ),
    ],
)
def test_config_errors(test_instance, expected_exception):
    # Test invalid path
    with pytest.raises(expected_exception):
        check = InfinibandCheck('infiniband', {}, [test_instance])
        check.check({})


def test_device_without_ports_directory(aggregator, instance, caplog, mock_fs):
    # Test device without ports directory
    with mock.patch('os.path.isdir') as mock_isdir:
        mock_isdir.side_effect = lambda path: False if path.endswith('ports') else True

        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

        assert "Skipping device mlx5_0 as it does not have a ports directory" in caplog.text

        assert len(aggregator._metrics) == 0


@pytest.mark.parametrize(
    "directory_type, expected_message",
    [
        ('counters', 'as counters directory does not exist'),
        ('hw_counters', 'as hw_counters directory does not exist'),
    ],
    ids=[
        'counters directory does not exist',
        'hw_counters directory does not exist',
    ],
)
def test_device_without_directories(aggregator, instance, caplog, mock_fs, directory_type, expected_message):
    # Test device without counters or hw_counters directories
    with mock.patch('os.path.isdir') as mock_isdir:

        def mock_isdir_fn(path):
            if path.endswith(directory_type):
                return False
            return True

        mock_isdir.side_effect = mock_isdir_fn

        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

        assert "Skipping device" in caplog.text
        assert expected_message in caplog.text


def test_alternative_path(aggregator, mock_fs):
    # A configured path that doesn't exist falls back to the same path under /host
    instance = {'infiniband_path': '/sys/class/infiniband'}
    with mock.patch('os.path.exists') as mock_exists:
        mock_exists.side_effect = lambda x: not x.startswith('/sys')

        check = InfinibandCheck('infiniband', {}, [instance])
        assert check.base_path == '/host/sys/class/infiniband'


HOST_PATH = '/host/sys/class/infiniband'
SYS_PATH = '/sys/class/infiniband'


def _host_fs(host):
    # os.path.isdir and os.listdir for a given state of the host's sysfs under /host:
    # 'full' (whole /sys mounted), 'partial' (only the class directory, so the device symlinks
    # don't resolve), 'empty' (no RDMA driver loaded yet) or 'missing' (a host install).
    def isdir(path):
        if path.startswith('/host') and (host == 'missing' or (host == 'partial' and path.endswith('ports'))):
            return False
        # The container's own /sys has compat devices: ports without counters or hw_counters.
        if path.startswith('/sys') and path.endswith(('/counters', '/hw_counters')):
            return False
        return _is_valid_directory(path)

    def listdir(path):
        if path.startswith('/host') and host == 'missing':
            raise FileNotFoundError(path)
        if path == HOST_PATH and host == 'empty':
            return []
        return _get_directory_contents(path)

    return isdir, listdir


@pytest.mark.parametrize(
    'configured, host, expected',
    [
        (None, 'missing', SYS_PATH),
        (None, 'partial', SYS_PATH),
        (None, 'empty', SYS_PATH),
        (SYS_PATH, 'full', SYS_PATH),
    ],
    ids=['host install', 'partial host mount', 'no host devices yet', 'configured path is kept'],
)
def test_path_choice(mock_fs, configured, host, expected):
    instance = {} if configured is None else {'infiniband_path': configured}
    isdir, listdir = _host_fs(host)
    with mock.patch('os.path.isdir', side_effect=isdir), mock.patch('os.listdir', side_effect=listdir):
        check = InfinibandCheck('infiniband', {}, [instance])
    assert check.base_path == expected


def test_counters_collected_in_container(aggregator, instance, mock_fs):
    # Regression: in a container, /sys/class/infiniband has ports without counters, so the check
    # sent only port state and rate. With the host's /sys mounted, the counters must be collected.
    isdir, listdir = _host_fs('full')
    with mock.patch('os.path.isdir', side_effect=isdir), mock.patch('os.listdir', side_effect=listdir):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    for counter in MOCK_RDMA_COUNTER_DATA:
        aggregator.assert_metric(f'infiniband.rdma.{counter}')
    aggregator.assert_metrics_using_metadata(METADATA_METRICS, check_submission_type=True)


def test_host_path_chosen_once_driver_loads(aggregator, instance, mock_fs):
    # On Kubernetes, a driver DaemonSet can load the RDMA driver after the Agent starts.
    isdir, listdir = _host_fs('empty')
    with mock.patch('os.path.isdir', side_effect=isdir), mock.patch('os.listdir', side_effect=listdir):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})
    aggregator.assert_metric('infiniband.rdma.rx_bytes', count=0)

    isdir, listdir = _host_fs('full')
    with mock.patch('os.path.isdir', side_effect=isdir), mock.patch('os.listdir', side_effect=listdir):
        check.check({})
    aggregator.assert_metric('infiniband.rdma.rx_bytes', count=1)


def test_check_recovers_when_rdma_core_loads_late(aggregator, instance, mock_fs):
    # Before the RDMA core module loads, neither class directory exists. The instance must still be
    # created, report the missing path on each run, and collect once the directories appear.
    def no_dir(path):
        raise FileNotFoundError(path)

    with (
        mock.patch('os.path.exists', return_value=False),
        mock.patch('os.path.isdir', return_value=False),
        mock.patch('os.listdir', side_effect=no_dir),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        with pytest.raises(Exception, match='does not exist'):
            check.check({})

    isdir, listdir = _host_fs('full')
    with mock.patch('os.path.isdir', side_effect=isdir), mock.patch('os.listdir', side_effect=listdir):
        check.check({})
    aggregator.assert_metric('infiniband.rdma.rx_bytes', count=1)


def test_data_counters_are_scaled_to_bytes(aggregator, instance, mock_fs):
    # IBTA defines PortRcvData/PortXmitData in units of 4-byte words, and the kernel applies
    # the >> 2 itself (mlx5 pma_cnt_ext_assign). metadata.csv declares these metrics in bytes,
    # so the raw sysfs value has to be multiplied by 4. The divisor is a fixed 4 per spec,
    # independent of link width, so this is not a per-device calculation.
    # Mock values are port_rcv_data=1000 and port_xmit_data=2000.
    instance = {'tags': ['custom:tag'], 'collection_type': 'both'}
    check = InfinibandCheck('infiniband', {}, [instance])
    check.check({})

    tags = _base_tags()
    aggregator.assert_metric('infiniband.port_rcv_data', value=4000, tags=tags, count=1)
    aggregator.assert_metric('infiniband.port_xmit_data', value=8000, tags=tags, count=1)
    # The scaling is applied once before submission, so both flavours carry it.
    aggregator.assert_metric('infiniband.port_rcv_data.count', value=4000, tags=tags, count=1)
    aggregator.assert_metric('infiniband.port_xmit_data.count', value=8000, tags=tags, count=1)


def test_phys_state_tag_is_normalized(aggregator, instance, mock_fs):
    # The kernel's phys_state table holds CamelCase names, one value with an internal space
    # ("Phy Test"), and "<unknown>" for index 0 or any out-of-range value. Emitting the raw
    # string produces a malformed tag value, and never matches a monitor filtering on
    # snake_case -- which is why the shipped physical_state monitor cannot fire on
    # link_error_recovery. Status tags must go through _normalize_tag_value like every other
    # tag this check emits.
    with mock.patch.dict(MOCK_STATUS_DATA, {'phys_state': '7: Phy Test'}):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    expected_tags = _base_tags() + ['port_phys_state:phy_test']
    aggregator.assert_metric('infiniband.port_phys_state', value=7, tags=expected_tags, count=1)


def test_configured_counters_absent_from_sysfs_are_logged(aggregator, instance, caplog, mock_fs):
    # Under glob-and-filter a wrong counter name produces no error, no warning and no metric
    # -- it is indistinguishable from a counter the hardware does not expose. That is how ~23
    # names which can never match a kernel file survived in the shipped allowlists. Logging
    # the difference makes the next round of drift visible instead of silent.
    # The mock exposes 4 of the configured counters, so symbol_error is absent by construction.
    check = InfinibandCheck('infiniband', {}, [instance])
    check.check({})

    assert "configured but not found" in caplog.text
    assert "symbol_error" in caplog.text


def test_phy_health_metrics(aggregator, mock_fs):
    # The PHY health metrics come from the ethtool stats of the netdev backing the port
    # (SIOCETHTOOL), not from sysfs, because the mlx5 FEC/BER counters are only exposed
    # there. Bit error ratios need the delta between two collections, so the first run
    # must submit only the counters.
    instance = {'tags': ['custom:tag'], 'collection_type': 'both'}
    check = InfinibandCheck('infiniband', {}, [instance])
    check.check({})

    tags = _base_tags()
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected.count', metric_type=aggregator.MONOTONIC_COUNT, value=100, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.fec.uncorrected', metric_type=aggregator.GAUGE, value=5, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.fec.uncorrected.count', metric_type=aggregator.MONOTONIC_COUNT, value=5, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.link_down_events', metric_type=aggregator.GAUGE, value=2, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.link_down_events.count', metric_type=aggregator.MONOTONIC_COUNT, value=2, tags=tags, count=1
    )
    aggregator.assert_metric('infiniband.phy.ber.raw', count=0)
    aggregator.assert_metric('infiniband.phy.ber.effective', count=0)


def test_phy_ber_ratios(aggregator, instance, mock_fs):
    # The raw (pre-FEC) ratio is the corrected-bit delta over the received-bit delta and
    # the effective (post-FEC) one the PCS symbol error delta over the received-bit
    # delta, per the kernel's mlx5 counter documentation.
    first_sample = dict(MOCK_PHY_ETHTOOL_STATS)
    second_sample = {
        'rx_bits_phy': 2_000_000,
        'rx_corrected_bits_phy': 250,
        'rx_pcs_symbol_err_phy': 9,
        'link_down_events_phy': 3,
    }

    with mock.patch('datadog_checks.infiniband.ethtool.get_ethtool_stats', side_effect=[first_sample, second_sample]):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})
        check.check({})

    tags = _base_tags()
    aggregator.assert_metric(
        'infiniband.phy.ber.raw',
        metric_type=aggregator.GAUGE,
        value=(250 - 100) / (2_000_000 - 1_000_000),
        tags=tags,
        count=1,
    )
    aggregator.assert_metric(
        'infiniband.phy.ber.effective',
        metric_type=aggregator.GAUGE,
        value=(9 - 5) / (2_000_000 - 1_000_000),
        tags=tags,
        count=1,
    )


def test_phy_ber_ratios_skipped_after_counter_reset(aggregator, instance, mock_fs):
    # The ethtool counters reset with the adapter (driver reload, firmware reset), so a
    # counter going backwards must drop the ratio of that interval instead of producing a
    # negative or wildly wrong error rate. The sample is still kept, so the next interval
    # computes a ratio again.
    first_sample = dict(MOCK_PHY_ETHTOOL_STATS)
    reset_sample = {
        'rx_bits_phy': 100,
        'rx_corrected_bits_phy': 1,
        'rx_pcs_symbol_err_phy': 0,
        'link_down_events_phy': 0,
    }
    third_sample = {
        'rx_bits_phy': 1_000,
        'rx_corrected_bits_phy': 3,
        'rx_pcs_symbol_err_phy': 1,
        'link_down_events_phy': 0,
    }

    with mock.patch(
        'datadog_checks.infiniband.ethtool.get_ethtool_stats',
        side_effect=[first_sample, reset_sample, third_sample],
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})
        check.check({})
        check.check({})

    tags = _base_tags()
    aggregator.assert_metric(
        'infiniband.phy.ber.raw',
        metric_type=aggregator.GAUGE,
        value=(3 - 1) / (1_000 - 100),
        tags=tags,
        count=1,
    )
    aggregator.assert_metric(
        'infiniband.phy.ber.effective',
        metric_type=aggregator.GAUGE,
        value=(1 - 0) / (1_000 - 100),
        tags=tags,
        count=1,
    )


def test_phy_health_metrics_on_bonded_roce_port(aggregator, instance, mock_fs):
    # On bonded RoCE ports the GID netdev is the bond, which does not pass ethtool stats
    # through, and the kernel associates the RDMA device with its own PF netdev under
    # device/net. The check must resolve the counters through the PF netdev, not the bond.
    gid_attrs = {'0': {'netdev': 'intranet', 'type': 'RoCE v2'}}
    bond_member_stats = dict(MOCK_PHY_ETHTOOL_STATS)

    with (
        mock.patch('tests.conftest.MOCK_GID_ATTRS', gid_attrs),
        mock.patch('tests.conftest.MOCK_DEVICE_NETDEVS', ['enP22p3s0f0np0']),
        mock.patch(
            'datadog_checks.infiniband.ethtool.get_ethtool_stats',
            side_effect=lambda iface: {} if iface == 'intranet' else bond_member_stats,
        ),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    tags = [t if t != 'netdev:ens5f0' else 'netdev:intranet' for t in _base_tags()]
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.fec.uncorrected', metric_type=aggregator.GAUGE, value=5, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.link_down_events', metric_type=aggregator.GAUGE, value=2, tags=tags, count=1
    )


def test_phy_health_multi_netdev_function_selects_matching_dev_port(aggregator, instance, mock_fs):
    # A PCI function can own several netdevs (dual-port HCAs, switchdev representors):
    # only the netdev whose dev_port matches this IB port carries its counters. The
    # wrong-port netdev ('a_port2_netdev') sorts before the matching one ('z_port1_netdev'),
    # and the GID fallback returns empty stats, so the test fails if dev_port filtering is
    # removed or if device/net candidates are skipped.
    other_port_stats = {
        'rx_bits_phy': 1_000_000,
        'rx_corrected_bits_phy': 777,
        'rx_pcs_symbol_err_phy': 0,
        'link_down_events_phy': 9,
    }

    def _stats_for(iface):
        if iface == 'a_port2_netdev':
            return other_port_stats
        if iface == 'z_port1_netdev':
            return dict(MOCK_PHY_ETHTOOL_STATS)
        return {}

    with (
        mock.patch('tests.conftest.MOCK_DEVICE_NETDEVS', ['a_port2_netdev', 'z_port1_netdev']),
        mock.patch('tests.conftest.MOCK_NETDEV_DEV_PORTS', {'z_port1_netdev': '0', 'a_port2_netdev': '1'}),
        mock.patch('datadog_checks.infiniband.ethtool.get_ethtool_stats', side_effect=_stats_for),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    tags = _base_tags()
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.link_down_events', metric_type=aggregator.GAUGE, value=2, tags=tags, count=1
    )


def test_phy_health_sole_parent_netdev_with_wrong_dev_port_falls_back_to_gid(aggregator, instance, mock_fs):
    # On a multiport RDMA device whose parent device/net lists a single netdev for another
    # port, dev_port mismatches and the check must fall back to the port's GID netdev.
    other_port_stats = {
        'rx_bits_phy': 1_000_000,
        'rx_corrected_bits_phy': 777,
        'rx_pcs_symbol_err_phy': 0,
        'link_down_events_phy': 9,
    }

    with (
        mock.patch('tests.conftest.MOCK_DEVICE_NETDEVS', ['port2_netdev']),
        mock.patch('tests.conftest.MOCK_NETDEV_DEV_PORTS', {'port2_netdev': '1'}),
        mock.patch(
            'datadog_checks.infiniband.ethtool.get_ethtool_stats',
            side_effect=lambda iface: other_port_stats if iface == 'port2_netdev' else dict(MOCK_PHY_ETHTOOL_STATS),
        ),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    tags = _base_tags()
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=tags, count=1
    )


def test_phy_ber_resets_when_netdev_changes(aggregator, instance, mock_fs):
    # If the backing netdev for (device, port) changes between scrapes, the previous
    # netdev's totals must not be subtracted from the new netdev's totals.
    second_netdev_stats = {
        'rx_bits_phy': 2_000_000,
        'rx_corrected_bits_phy': 500_000,
        'rx_pcs_symbol_err_phy': 10,
        'link_down_events_phy': 2,
    }

    with mock.patch('tests.conftest.MOCK_NETDEV_DEV_PORTS', {'ens5f0': '0', 'ens5f1': '0'}):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})
        with (
            mock.patch('tests.conftest.MOCK_DEVICE_NETDEVS', ['ens5f1']),
            mock.patch('datadog_checks.infiniband.ethtool.get_ethtool_stats', return_value=second_netdev_stats),
        ):
            check.check({})

    aggregator.assert_metric('infiniband.phy.ber.raw', count=0)
    aggregator.assert_metric('infiniband.phy.ber.effective', count=0)


def test_phy_health_unverified_sole_netdev_skipped_on_multiport_device(aggregator, instance, mock_fs):
    # If dev_port/dev_id are unreadable on a sole device/net entry, only single-port RDMA
    # devices may use it unverified; a multiport device must fall back to each port's GID.
    parent_stats = {
        'rx_bits_phy': 1_000_000,
        'rx_corrected_bits_phy': 777,
        'rx_pcs_symbol_err_phy': 0,
        'link_down_events_phy': 9,
    }
    real_listdir = os.listdir

    def _listdir(path):
        if path.endswith('ports'):
            return ['1', '2']
        return real_listdir(path)

    with (
        mock.patch('os.listdir', side_effect=_listdir),
        mock.patch('tests.conftest.MOCK_DEVICE_NETDEVS', ['parent_netdev']),
        mock.patch('tests.conftest.MOCK_NETDEV_DEV_PORTS', {}),
        mock.patch.object(InfinibandCheck, '_get_netdev_dev_port', return_value=None),
        mock.patch(
            'datadog_checks.infiniband.ethtool.get_ethtool_stats',
            side_effect=lambda iface: parent_stats if iface == 'parent_netdev' else dict(MOCK_PHY_ETHTOOL_STATS),
        ),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    for port in ('1', '2'):
        tags = [t if t != 'port:1' else f'port:{port}' for t in _base_tags()]
        aggregator.assert_metric(
            'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=tags, count=1
        )


def test_phy_ber_resets_when_ifindex_changes_or_source_disappears(aggregator, instance, mock_fs):
    # Rebinding an interface with the same name changes its ifindex; the previous
    # instance's totals must not be subtracted from the replacement's totals.
    replacement_stats = {
        'rx_bits_phy': 1_100_000,
        'rx_corrected_bits_phy': 900_100,
        'rx_pcs_symbol_err_phy': 10,
        'link_down_events_phy': 2,
    }

    with mock.patch.object(InfinibandCheck, '_get_netdev_ifindex', side_effect=['10', '11']):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})
        with mock.patch('datadog_checks.infiniband.ethtool.get_ethtool_stats', return_value=replacement_stats):
            check.check({})

    aggregator.assert_metric('infiniband.phy.ber.raw', count=0)
    aggregator.assert_metric('infiniband.phy.ber.effective', count=0)


def test_phy_health_skipped_when_host_netdev_mismatches_pod_netns(aggregator, mock_fs):
    # When host sysfs is read via /host without hostNetwork, a colliding interface name in
    # the pod's network namespace has a different ifindex/address and must not be queried.
    instance = {'tags': ['custom:tag'], 'infiniband_path': '/host/sys/class/infiniband'}

    def _read_sysfs(self, path):
        if path == '/host/sys/class/net/ens5f0/address':
            return 'aa:bb:cc:dd:ee:01'
        if path == '/sys/class/net/ens5f0/address':
            return '02:42:ac:11:00:02'
        return orig_read(self, path)

    orig_read = InfinibandCheck._read_sysfs_file
    with mock.patch.object(InfinibandCheck, '_read_sysfs_file', _read_sysfs):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    aggregator.assert_metric('infiniband.phy.fec.corrected', count=0)
    aggregator.assert_metric('infiniband.phy.ber.raw', count=0)


def test_phy_health_continues_when_device_net_disappears(aggregator, instance, mock_fs):
    # If device/net vanishes between isdir() and listdir(), the check must fall back to
    # GID netdevs rather than aborting the scrape.
    real_listdir = os.listdir

    def _listdir(path):
        if path.endswith('device/net'):
            raise FileNotFoundError(path)
        return real_listdir(path)

    with mock.patch('os.listdir', side_effect=_listdir):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=_base_tags(), count=1
    )


def test_phy_health_multi_netdev_without_dev_port_match_falls_back_to_gid(aggregator, instance, mock_fs):
    # When none of the function's netdevs matches the port's dev_port, the netdevs
    # cannot be attributed to the port; the check falls back to the GID netdevs instead
    # of guessing from the sorted order.
    other_port_stats = {
        'rx_bits_phy': 1_000_000,
        'rx_corrected_bits_phy': 777,
        'rx_pcs_symbol_err_phy': 0,
        'link_down_events_phy': 9,
    }

    with (
        mock.patch('tests.conftest.MOCK_DEVICE_NETDEVS', ['port2_netdev', 'port3_netdev']),
        mock.patch('tests.conftest.MOCK_NETDEV_DEV_PORTS', {'port2_netdev': '1', 'port3_netdev': '2'}),
        mock.patch(
            'datadog_checks.infiniband.ethtool.get_ethtool_stats',
            side_effect=lambda iface: other_port_stats if iface != 'ens5f0' else dict(MOCK_PHY_ETHTOOL_STATS),
        ),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    tags = _base_tags()
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=tags, count=1
    )


def test_phy_health_symlinked_infiniband_path(aggregator, instance, mock_fs):
    # A symlinked infiniband_path must resolve to its real sysfs location before the net
    # root is derived: without the resolution the check looks for identity attributes
    # next to the symlink (/mnt/net/...), where they do not exist, and rejects every
    # candidate as a namespace mismatch.
    real_isdir, real_realpath, real_read, real_listdir = (
        os.path.isdir,
        os.path.realpath,
        InfinibandCheck._read_sysfs_file,
        os.listdir,
    )

    def _isdir(path):
        if path.startswith('/mnt/rdma'):
            return _is_valid_directory(path.replace('/mnt/rdma', '/sys/class/infiniband'))
        return real_isdir(path)

    def _realpath(path):
        return '/sys/class/infiniband' if path == '/mnt/rdma' else real_realpath(path)

    def _read(self, path):
        # Attributes under the invented /mnt/net root do not exist.
        if path.startswith('/mnt/net/'):
            return None
        return real_read(self, path)

    def _listdir(path):
        if path == '/mnt/rdma':
            return _get_directory_contents('/sys/class/infiniband')
        return real_listdir(path)

    with (
        mock.patch('os.path.isdir', side_effect=_isdir),
        mock.patch('os.path.realpath', side_effect=_realpath),
        mock.patch.object(InfinibandCheck, '_read_sysfs_file', _read),
        mock.patch('os.listdir', side_effect=_listdir),
    ):
        check = InfinibandCheck('infiniband', {}, [dict(instance, infiniband_path='/mnt/rdma')])
        check.check({})

    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=_base_tags(), count=1
    )


def test_phy_count_metrics_skipped_when_interface_changes(aggregator, instance, mock_fs):
    # A replacement interface's cumulative totals are unrelated to the previous ones:
    # the interval after the change must not submit them as new events, while the gauge
    # flavour keeps reporting the current totals.
    replacement_stats = {
        'rx_bits_phy': 2_000_000,
        'rx_corrected_bits_phy': 1000,
        'rx_pcs_symbol_err_phy': 9,
        'link_down_events_phy': 3,
    }

    with mock.patch.object(InfinibandCheck, '_get_netdev_ifindex', side_effect=['10', '11']):
        check = InfinibandCheck('infiniband', {}, [dict(instance, collection_type='both')])
        check.check({})
        with mock.patch('datadog_checks.infiniband.ethtool.get_ethtool_stats', return_value=replacement_stats):
            check.check({})

    tags = _base_tags()
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=100, tags=tags, count=1
    )
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected', metric_type=aggregator.GAUGE, value=1000, tags=tags, count=1
    )
    # Only the first interval's totals are submitted as counts.
    aggregator.assert_metric(
        'infiniband.phy.fec.corrected.count', metric_type=aggregator.MONOTONIC_COUNT, value=100, tags=tags, count=1
    )
    aggregator.assert_metric('infiniband.phy.fec.corrected.count', value=1000, count=0)


def test_phy_health_skipped_without_netdev(aggregator, instance, caplog, mock_fs):
    # Ports with an InfiniBand link layer and no netdev of their own (no IPoIB, empty
    # device/net and empty GID netdevs) cannot emit PHY health metrics at all.
    with (
        mock.patch('tests.conftest.MOCK_GID_ATTRS', {}),
        mock.patch('tests.conftest.MOCK_DEVICE_NETDEVS', []),
    ):
        check = InfinibandCheck('infiniband', {}, [instance])
        check.check({})

    aggregator.assert_metric('infiniband.phy.fec.corrected', count=0)
    aggregator.assert_metric('infiniband.phy.ber.raw', count=0)
    assert 'no netdev exposes them' in caplog.text


def test_check_skipped_when_gpu_monitoring_disabled(instance, mock_fs):
    # The check ships as part of the GPU monitoring SKU. With gpu.enabled off the instance
    # must be skipped outright rather than collecting a partial set of metrics.
    # mock_fs makes the sysfs path resolve so that the gate is the only reason to raise.
    with mock.patch.dict(datadog_agent._config, {'gpu.enabled': False}):
        with pytest.raises(SkipInstanceError):
            InfinibandCheck('infiniband', {}, [instance])
