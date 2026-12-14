# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import array
import struct
from unittest import mock

import pytest

from datadog_checks.infiniband import ethtool

MOCK_STATS = {
    'rx_bits_phy': 42,
    'rx_corrected_bits_phy': 7,
}


def ioctl_emulator(stats):
    """
    Emulate the kernel side of the SIOCETHTOOL ioctls: write the string-set length for
    ETHTOOL_GSSET_INFO, the counter names for ETHTOOL_GSTRINGS and the counter values for
    ETHTOOL_GSTATS, like the network check's ethtool test does.
    """
    names = list(stats)

    def _ioctl(iface, sckt, data):
        (cmd,) = struct.unpack('I', data[0:4])
        if cmd == ethtool.ETHTOOL_GSSET_INFO:
            data[:] = array.array('B', struct.pack('8xQI', 1 << ethtool.ETH_SS_STATS, len(names)))
        elif cmd == ethtool.ETHTOOL_GSTRINGS:
            for i, name in enumerate(names):
                encoded = name.encode('utf-8').ljust(ethtool.ETH_GSTRING_LEN, b'\x00')
                offset = 12 + ethtool.ETH_GSTRING_LEN * i
                data[offset : offset + ethtool.ETH_GSTRING_LEN] = array.array('B', encoded)
        elif cmd == ethtool.ETHTOOL_GSTATS:
            for i, name in enumerate(names):
                struct.pack_into('Q', data, 8 + 8 * i, stats[name])
        else:
            raise ValueError(f'unexpected ethtool command {cmd}')

    return _ioctl


def test_get_ethtool_stats(aggregator):
    # The ioctl exchange must decode the same string set `ethtool -S` reports into a
    # {counter: value} mapping.
    with mock.patch('datadog_checks.infiniband.ethtool._send_ethtool_ioctl', side_effect=ioctl_emulator(MOCK_STATS)):
        assert ethtool.get_ethtool_stats('mlx5_0') == MOCK_STATS


def test_get_ethtool_stats_without_string_set(aggregator):
    # A driver that reports no stats string set (sset_mask 0) must yield an empty mapping
    # rather than an ioctl error.

    def _ioctl(iface, sckt, data):
        (cmd,) = struct.unpack('I', data[0:4])
        if cmd == ethtool.ETHTOOL_GSSET_INFO:
            data[:] = array.array('B', struct.pack('8xQI', 0, 0))
        elif cmd == ethtool.ETHTOOL_GSTRINGS:
            data[:] = array.array('B', struct.pack('III', ethtool.ETHTOOL_GSTRINGS, ethtool.ETH_SS_STATS, 0))
        else:
            raise ValueError(f'unexpected ethtool command {cmd}')

    with mock.patch('datadog_checks.infiniband.ethtool._send_ethtool_ioctl', side_effect=_ioctl):
        assert ethtool.get_ethtool_stats('mlx5_0') == {}


@pytest.mark.parametrize(
    'patch_target, patch_args',
    [
        ('datadog_checks.infiniband.ethtool._send_ethtool_ioctl', {'side_effect': OSError('mock error')}),
        ('datadog_checks.infiniband.ethtool.socket.socket', {'side_effect': OSError('mock error')}),
        ('datadog_checks.infiniband.ethtool.fcntl', {'new': None}),
    ],
    ids=['ioctl failure', 'socket failure', 'platform without fcntl'],
)
def test_get_ethtool_stats_failures(aggregator, patch_target, patch_args):
    # Unsupported interfaces and platforms must read as "no stats" (empty mapping), not
    # as an error: the check treats the empty mapping as absent PHY counters.
    with mock.patch(patch_target, **patch_args):
        assert ethtool.get_ethtool_stats('mlx5_0') == {}


def test_get_ethtool_stats_mismatched_count(aggregator):
    # If the driver's stats set changes between ETHTOOL_GSSET_INFO and ETHTOOL_GSTATS,
    # the kernel can return success with n_stats=0 (leaving the buffer zero-filled).
    # Returning {} prevents decoding zeros as valid counters or overwriting BER baselines.
    base_ioctl = ioctl_emulator(MOCK_STATS)

    def _ioctl(iface, sckt, data):
        (cmd,) = struct.unpack('I', data[0:4])
        if cmd == ethtool.ETHTOOL_GSTATS:
            struct.pack_into('I', data, 4, 0)
        else:
            base_ioctl(iface, sckt, data)

    with mock.patch('datadog_checks.infiniband.ethtool._send_ethtool_ioctl', side_effect=_ioctl):
        assert ethtool.get_ethtool_stats('mlx5_0') == {}


def test_get_ethtool_stats_empty_iface(aggregator):
    # An empty netdev name cannot reach an ioctl; guard before any socket is opened.
    with mock.patch('datadog_checks.infiniband.ethtool.socket.socket') as socket_mock:
        assert ethtool.get_ethtool_stats('') == {}
        socket_mock.assert_not_called()
