# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import array
import re
import socket
import struct
import subprocess
import sys

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

SIOCETHTOOL = 0x8946
ETHTOOL_GLINKSETTINGS = 0x0000004C
# struct ethtool_link_settings fixed header (include/uapi/linux/ethtool.h):
#   __u32 cmd, __u32 speed, 7 * __u8, __s8 link_mode_masks_nwords, 4 * __u8, __u32 reserved[7]
ETHTOOL_LINK_SETTINGS_HEADER_FMT = "=II7Bb4B7I"
ETHTOOL_LINK_SETTINGS_HEADER_SIZE = struct.calcsize(ETHTOOL_LINK_SETTINGS_HEADER_FMT)
IFNAMSIZ = 16
IFREQ_SIZE = 40

# Linux uAPI enum ethtool_link_mode_bit_indices -> (speed_bps, lane_count)
# Covers high-speed Ethernet/RoCE link modes (10G through 1.6T).
ETHTOOL_LINK_MODES: dict[int, tuple[float, int]] = {
    # 10G (1 lane)
    12: (10e9, 1),  # 10000baseT
    42: (10e9, 1),  # 10000baseCR
    43: (10e9, 1),  # 10000baseSR
    44: (10e9, 1),  # 10000baseLR
    45: (10e9, 1),  # 10000baseLRM
    46: (10e9, 1),  # 10000baseER
    # 20G (2 lanes)
    21: (20e9, 2),  # 20000baseMLD2
    22: (20e9, 2),  # 20000baseKR2
    # 25G (1 lane)
    31: (25e9, 1),  # 25000baseCR
    32: (25e9, 1),  # 25000baseKR
    33: (25e9, 1),  # 25000baseSR
    # 40G (4 lanes)
    23: (40e9, 4),  # 40000baseKR4
    24: (40e9, 4),  # 40000baseCR4
    25: (40e9, 4),  # 40000baseSR4
    26: (40e9, 4),  # 40000baseLR4
    # 50G (2 lanes)
    34: (50e9, 2),  # 50000baseCR2
    35: (50e9, 2),  # 50000baseKR2
    40: (50e9, 2),  # 50000baseSR2
    # 50G (1 lane)
    52: (50e9, 1),  # 50000baseKR
    53: (50e9, 1),  # 50000baseSR
    54: (50e9, 1),  # 50000baseCR
    55: (50e9, 1),  # 50000baseLR_ER_FR
    56: (50e9, 1),  # 50000baseDR
    # 56G (4 lanes)
    27: (56e9, 4),  # 56000baseKR4
    28: (56e9, 4),  # 56000baseCR4
    29: (56e9, 4),  # 56000baseSR4
    30: (56e9, 4),  # 56000baseLR4
    # 100G (4 lanes)
    36: (100e9, 4),  # 100000baseKR4
    37: (100e9, 4),  # 100000baseSR4
    38: (100e9, 4),  # 100000baseCR4
    39: (100e9, 4),  # 100000baseLR4_ER4
    # 100G (2 lanes)
    57: (100e9, 2),  # 100000baseKR2
    58: (100e9, 2),  # 100000baseSR2
    59: (100e9, 2),  # 100000baseCR2
    60: (100e9, 2),  # 100000baseLR2_ER2_FR2
    61: (100e9, 2),  # 100000baseDR2
    # 100G (1 lane)
    75: (100e9, 1),  # 100000baseKR
    76: (100e9, 1),  # 100000baseSR
    77: (100e9, 1),  # 100000baseLR_ER_FR
    78: (100e9, 1),  # 100000baseCR
    79: (100e9, 1),  # 100000baseDR
    # 200G (4 lanes)
    62: (200e9, 4),  # 200000baseKR4
    63: (200e9, 4),  # 200000baseSR4
    64: (200e9, 4),  # 200000baseLR4_ER4_FR4
    65: (200e9, 4),  # 200000baseDR4
    66: (200e9, 4),  # 200000baseCR4
    # 200G (2 lanes)
    80: (200e9, 2),  # 200000baseKR2
    81: (200e9, 2),  # 200000baseSR2
    82: (200e9, 2),  # 200000baseLR2_ER2_FR2
    83: (200e9, 2),  # 200000baseDR2
    84: (200e9, 2),  # 200000baseCR2
    # 200G (1 lane)
    103: (200e9, 1),  # 200000baseCR
    104: (200e9, 1),  # 200000baseKR
    105: (200e9, 1),  # 200000baseDR
    106: (200e9, 1),  # 200000baseDR_2
    107: (200e9, 1),  # 200000baseSR
    108: (200e9, 1),  # 200000baseVR
    # 400G (8 lanes)
    69: (400e9, 8),  # 400000baseKR8
    70: (400e9, 8),  # 400000baseSR8
    71: (400e9, 8),  # 400000baseLR8_ER8_FR8
    72: (400e9, 8),  # 400000baseDR8
    73: (400e9, 8),  # 400000baseCR8
    # 400G (4 lanes)
    85: (400e9, 4),  # 400000baseKR4
    86: (400e9, 4),  # 400000baseSR4
    87: (400e9, 4),  # 400000baseLR4_ER4_FR4
    88: (400e9, 4),  # 400000baseDR4
    89: (400e9, 4),  # 400000baseCR4
    # 400G (2 lanes)
    109: (400e9, 2),  # 400000baseCR2
    110: (400e9, 2),  # 400000baseKR2
    111: (400e9, 2),  # 400000baseDR2
    112: (400e9, 2),  # 400000baseDR2_2
    113: (400e9, 2),  # 400000baseSR2
    114: (400e9, 2),  # 400000baseVR2
    # 800G (8 lanes)
    93: (800e9, 8),  # 800000baseCR8
    94: (800e9, 8),  # 800000baseKR8
    95: (800e9, 8),  # 800000baseDR8
    96: (800e9, 8),  # 800000baseDR8_2
    97: (800e9, 8),  # 800000baseSR8
    98: (800e9, 8),  # 800000baseVR8
    # 800G (4 lanes)
    115: (800e9, 4),  # 800000baseCR4
    116: (800e9, 4),  # 800000baseKR4
    117: (800e9, 4),  # 800000baseDR4
    118: (800e9, 4),  # 800000baseDR4_2
    119: (800e9, 4),  # 800000baseSR4
    120: (800e9, 4),  # 800000baseVR4
    # 1600G (8 lanes)
    121: (1600e9, 8),  # 1600000baseCR8
    122: (1600e9, 8),  # 1600000baseKR8
    123: (1600e9, 8),  # 1600000baseDR8
    124: (1600e9, 8),  # 1600000baseDR8_2
}

# libibmad (smpquery PortInfo) reports wire signaling rates per lane (e.g. 25.78125 Gbps for EDR,
# 53.125 Gbps for HDR, 106.25 Gbps for NDR, 212.5 Gbps for XDR), whereas the kernel's sysfs
# rate_show() reports effective IBTA data rates per lane (25, 50, 100, 200 Gb/sec). Mapping wire
# rates to the kernel's effective per-lane rates keeps port.rate.max directly comparable to port.rate.
IB_SIGNALING_TO_EFFECTIVE_BPS: dict[float, float] = {
    2.5: 2.5e9,  # SDR
    5.0: 5.0e9,  # DDR
    10.0: 10.0e9,  # QDR / FDR10
    14.0625: 14.0e9,  # FDR (4X = 56 Gb/sec)
    25.78125: 25.0e9,  # EDR (4X = 100 Gb/sec)
    53.125: 50.0e9,  # HDR (4X = 200 Gb/sec)
    106.25: 100.0e9,  # NDR (4X = 400 Gb/sec)
    212.5: 200.0e9,  # XDR (4X = 800 Gb/sec)
}

SMPQUERY_WIDTH_RE = re.compile(r'(\d+)\s*X', re.IGNORECASE)
SMPQUERY_SPEED_RE = re.compile(r'(\d+(?:\.\d+)?)\s*Gbps', re.IGNORECASE)
SMPQUERY_SPEED_FIELDS = {"LinkSpeedSupported", "LinkSpeedExtSupported", "LinkSpeedExtSupported2"}
SMPQUERY_TIMEOUT_SECONDS = 5


def decode_ethtool_supported_modes(supported_words: list[int]) -> tuple[float | None, int | None]:
    """Return (max_rate_bps, max_width) from an ethtool supported link-mode bitmask."""
    max_rate: float | None = None
    max_width: int | None = None
    for word_idx, word in enumerate(supported_words):
        if not word:
            continue
        base_bit = word_idx * 32
        for bit_offset in range(32):
            if word & (1 << bit_offset):
                mode = ETHTOOL_LINK_MODES.get(base_bit + bit_offset)
                if mode is None:
                    continue
                rate_bps, width = mode
                if max_rate is None or rate_bps > max_rate:
                    max_rate = rate_bps
                if max_width is None or width > max_width:
                    max_width = width
    return max_rate, max_width


def query_ethtool_capabilities(netdev: str) -> tuple[float | None, int | None]:
    """Query supported max rate (bits/s) and lane width for a Linux netdev via ETHTOOL_GLINKSETTINGS."""
    if not sys.platform.startswith("linux") or fcntl is None or not netdev:
        return None, None

    ifname = netdev.encode("ascii", errors="ignore")[: IFNAMSIZ - 1].ljust(IFNAMSIZ, b"\x00")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            # Step 1: handshake with link_mode_masks_nwords=0 to learn mask length (-nwords).
            probe = array.array("B", struct.pack(ETHTOOL_LINK_SETTINGS_HEADER_FMT, ETHTOOL_GLINKSETTINGS, *([0] * 20)))
            ifr = bytearray((ifname + struct.pack("=P", probe.buffer_info()[0])).ljust(IFREQ_SIZE, b"\x00"))
            fcntl.ioctl(sock.fileno(), SIOCETHTOOL, ifr)
            nwords = -struct.unpack(ETHTOOL_LINK_SETTINGS_HEADER_FMT, probe.tobytes())[9]
            if nwords <= 0 or nwords > 16:
                return None, None

            # Step 2: fetch supported, advertising, and lp_advertising masks (3 * nwords u32s).
            header = struct.pack(
                ETHTOOL_LINK_SETTINGS_HEADER_FMT,
                ETHTOOL_GLINKSETTINGS,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                nwords,
                0,
                0,
                0,
                0,
                *([0] * 7),
            )
            buf = array.array("B", header + b"\x00" * (3 * nwords * 4))
            ifr = bytearray((ifname + struct.pack("=P", buf.buffer_info()[0])).ljust(IFREQ_SIZE, b"\x00"))
            fcntl.ioctl(sock.fileno(), SIOCETHTOOL, ifr)
            raw = buf.tobytes()
            supported = list(struct.unpack_from(f"={nwords}I", raw, ETHTOOL_LINK_SETTINGS_HEADER_SIZE))
            return decode_ethtool_supported_modes(supported)
    except OSError:
        return None, None


def parse_smpquery_portinfo(output: str) -> tuple[float | None, int | None]:
    """Parse `smpquery PortInfo` output into (max_rate_bps, max_width)."""
    max_width: int | None = None
    max_lane_bps: float | None = None

    for line in output.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().rstrip(".")
        if key == "LinkWidthSupported":
            widths = [int(m.group(1)) for m in SMPQUERY_WIDTH_RE.finditer(value)]
            if widths:
                max_width = max(widths)
        elif key in SMPQUERY_SPEED_FIELDS:
            for match in SMPQUERY_SPEED_RE.finditer(value):
                signaling_gbps = float(match.group(1))
                effective_bps = IB_SIGNALING_TO_EFFECTIVE_BPS.get(signaling_gbps, signaling_gbps * 1e9)
                if max_lane_bps is None or effective_bps > max_lane_bps:
                    max_lane_bps = effective_bps

    max_rate = max_lane_bps * max_width if (max_lane_bps is not None and max_width is not None) else None
    return max_rate, max_width


def query_smpquery_capabilities(device: str, port: str) -> tuple[float | None, int | None]:
    """Query local InfiniBand PortInfo capabilities via `smpquery` (zero-hop direct route)."""
    try:
        result = subprocess.run(
            ["smpquery", "-C", device, "-P", port, "-D", "PortInfo", "0", port],
            capture_output=True,
            text=True,
            timeout=SMPQUERY_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None

    if result.returncode != 0 or not result.stdout:
        return None, None

    return parse_smpquery_portinfo(result.stdout)


def query_port_max_capabilities(
    device: str,
    port: str,
    link_layer: str | None,
    netdev: str | None,
) -> tuple[float | None, int | None]:
    """Auto-detect (max_rate_bps, max_width) for an RDMA/InfiniBand port without user config.

    For Ethernet/RoCE ports backed by a netdev, queries supported link modes via
    ETHTOOL_GLINKSETTINGS (unprivileged). For native InfiniBand ports, queries local
    PortInfo via `smpquery` (requires UMAD access and an SMI-capable physical function).
    Returns (None, None) when capabilities cannot be determined automatically.
    """
    if netdev and (link_layer == "ethernet" or link_layer is None):
        rate_max, width_max = query_ethtool_capabilities(netdev)
        if rate_max is not None or width_max is not None:
            return rate_max, width_max

    if link_layer == "infiniband":
        rate_max, width_max = query_smpquery_capabilities(device, port)
        if rate_max is not None or width_max is not None:
            return rate_max, width_max

    if netdev:
        return query_ethtool_capabilities(netdev)

    return None, None
