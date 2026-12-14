# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os

import mock
import pytest

from datadog_checks.base.errors import SkipInstanceError
from datadog_checks.base.stubs import datadog_agent
from datadog_checks.infiniband import InfinibandCheck

from .common import (
    MOCK_DEVICE,
    MOCK_IB_COUNTER_DATA,
    MOCK_IB_UNSCALED_COUNTER_DATA,
    MOCK_PHY_ETHTOOL_STATS,
    MOCK_PORT,
    MOCK_RDMA_COUNTER_DATA,
    MOCK_STATUS_DATA,
)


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


def test_alternative_path(aggregator, instance, mock_fs):
    # Test alternative path
    with mock.patch('os.path.exists') as mock_exists:
        mock_exists.side_effect = lambda x: not x.startswith('/sys')

        check = InfinibandCheck('infiniband', {}, [instance])
        assert check.base_path.startswith('/host')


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
