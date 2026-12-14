# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

try:
    import fcntl
except ImportError:
    fcntl = None

import array
import socket
import struct

SIOCETHTOOL = 0x8946
ETHTOOL_GSTRINGS = 0x0000001B
ETHTOOL_GSSET_INFO = 0x00000037
ETHTOOL_GSTATS = 0x0000001D
ETH_SS_STATS = 0x1
ETH_GSTRING_LEN = 32


def _send_ethtool_ioctl(iface: str, sckt: socket.socket, data: array.array) -> None:
    ifr = struct.pack('16sP', iface.encode('utf-8'), data.buffer_info()[0])
    fcntl.ioctl(sckt.fileno(), SIOCETHTOOL, ifr)


def _byte_array_to_string(s: array.array) -> str:
    # b'hv_netvsc\x00\x00\x00\x00' -> 'hv_netvsc'
    return s.tobytes().partition(b'\x00')[0].decode('utf-8')


def _get_ethtool_gstringset(iface: str, sckt: socket.socket) -> list[str]:
    # Retrieve the names of all ethtool stats for the given interface.
    sset_info = array.array('B', struct.pack('IIQI', ETHTOOL_GSSET_INFO, 0, 1 << ETH_SS_STATS, 0))
    _send_ethtool_ioctl(iface, sckt, sset_info)
    sset_mask, sset_len = struct.unpack('8xQI', sset_info)
    if sset_mask == 0 or sset_len == 0:
        return []

    strings = array.array('B', struct.pack('III', ETHTOOL_GSTRINGS, ETH_SS_STATS, sset_len))
    strings.extend([0] * sset_len * ETH_GSTRING_LEN)
    _send_ethtool_ioctl(iface, sckt, strings)

    all_names = []
    for i in range(sset_len):
        offset = 12 + ETH_GSTRING_LEN * i
        all_names.append(_byte_array_to_string(strings[offset : offset + ETH_GSTRING_LEN]))
    return all_names


def _get_stat_value(stats: array.array, index: int) -> int:
    offset = 8 + 8 * index
    return struct.unpack('Q', stats[offset : offset + 8])[0]


def get_ethtool_stats(iface: str) -> dict[str, int]:
    """
    Return the ethtool stats of an interface as a {counter name: value} mapping, or an
    empty mapping when they cannot be read (unsupported interface, missing permissions,
    platform without SIOCETHTOOL, ...).

    The stats are the same string set `ethtool -S` reports and are driver-specific. mlx5
    exposes its PHY health counters (rx_corrected_bits_phy, rx_pcs_symbol_err_phy,
    rx_bits_phy, ...) there by default, which is what the PHY health metrics are built on.
    """
    if fcntl is None or not iface:
        return {}

    try:
        sckt = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, 0)
    except OSError:
        return {}

    try:
        stats_names = _get_ethtool_gstringset(iface, sckt)
        if not stats_names:
            return {}
        stats = array.array('B', struct.pack('II', ETHTOOL_GSTATS, len(stats_names)))
        stats.extend([0] * 8 * len(stats_names))
        _send_ethtool_ioctl(iface, sckt, stats)
        (returned_count,) = struct.unpack_from('I', stats, 4)
        if returned_count != len(stats_names):
            return {}
        return {name: _get_stat_value(stats, i) for i, name in enumerate(stats_names)}
    except OSError:
        return {}
    finally:
        sckt.close()
