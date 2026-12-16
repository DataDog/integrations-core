# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import array
import errno
import glob
import os
import select
import socket
import struct
import sys
from functools import partial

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

# Linux uAPI enum ethtool_link_mode_bit_indices -> (speed_bps, lane_count).
# Bit numbers are part of the stable Linux kernel uAPI (existing bits cannot be
# renumbered); only brand-new link modes beyond 1.6T (bit 124) would need additions.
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

# Linux RDMA UMAD uAPI (include/uapi/rdma/ib_user_mad.h & rdma_user_ioctl.h).
IB_USER_MAD_ENABLE_PKEY = 0x00001B03
IB_USER_MAD_UNREGISTER_AGENT = 0x40041B02
IB_USER_MAD_REGISTER_AGENT2 = 0xC0281B04
IB_USER_MAD_REG_REQ2_FMT = "=IIBBHIQQIB3s"
IB_USER_MAD_HDR_FMT = "=IIIII4s4s2s6B16s4sH6s"
IB_USER_MAD_HDR_SIZE = struct.calcsize(IB_USER_MAD_HDR_FMT)

IB_MGMT_CLASS_SUBN_DIRECTED_ROUTE = 0x81
IB_MGMT_METHOD_GET = 0x01
IB_MGMT_METHOD_GET_RESP = 0x81
IB_SMP_ATTR_PORT_INFO = 0x0015
# Bit 15 of the SMP status field is the Directed Route direction bit, not an error.
IB_SMP_STATUS_DIRECTION_MASK = 0x8000
IB_LID_PERMISSIVE = b"\xff\xff"
IB_MAD_SIZE = 256
IB_PORTINFO_OFFSET = 64
IB_PORTINFO_SIZE = 64
UMAD_TIMEOUT_MS = 1000

# IBTA PortInfo supported width & effective per-lane data rates (matching kernel rate_show()).
IB_WIDTH_BITS = ((0x01, 1), (0x10, 2), (0x02, 4), (0x04, 8), (0x08, 12))
IB_SPEED_BITS = ((0x01, 2.5e9), (0x02, 5.0e9), (0x04, 10.0e9))
IB_SPEED_EXT_BITS = ((0x01, 14.0e9), (0x02, 25.0e9), (0x04, 50.0e9), (0x08, 100.0e9))
IB_SPEED_EXT2_BITS = ((0x01, 200.0e9),)


# errnos meaning the device or interface is not ready yet (driver still loading,
# netdev being renamed or rebound, or firmware temporarily busy). Other errors are
# properties of the hardware or the Agent's permissions and do not change between runs.
TRANSIENT_ERRNOS = frozenset({errno.ENOENT, errno.ENODEV, errno.ENXIO, errno.EAGAIN, errno.EBUSY})


class TransientLookupError(Exception):
    """Port capabilities could not be read yet, but may be readable on a later run."""


def decode_ethtool_supported_modes(supported_words: list[int]) -> tuple[float | None, int | None]:
    """Return (max_rate_bps, max_width) from an ethtool supported link-mode bitmask.

    Link modes are explicit (speed, lane count) combinations, so the max width is
    the lane count of the fastest supported mode. A port that also lists a slower
    but wider legacy mode must not be reported with that wider width, or a full-speed
    link at fewer lanes would be flagged as degraded.
    """
    best: tuple[float, int] | None = None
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
                if best is None or rate_bps > best[0] or (rate_bps == best[0] and width > best[1]):
                    best = (rate_bps, width)
    if best is None:
        return None, None
    return best


def _read_sysfs_text(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _netdev_in_local_netns(netdev: str, sysfs_class_root: str, device: str | None = None) -> bool:
    """Verify `netdev` in the caller's netns is the same interface as under `sysfs_class_root`.

    When a containerized Agent reads host sysfs via `/host/sys/class`, SIOCETHTOOL
    still resolves interface names in the container's own network namespace. If the
    container has no matching interface—or an unrelated veth with the same name—we
    must not query it and attribute its capabilities to the host port.
    """
    if os.path.normpath(sysfs_class_root) == "/sys/class":
        return True

    candidates = [os.path.join(sysfs_class_root, "net", netdev)]
    if device:
        candidates.append(os.path.join(sysfs_class_root, "infiniband", device, "device", "net", netdev))

    host_net = next((p for p in candidates if os.path.isdir(p)), None)
    if host_net is None:
        return False

    local_net = os.path.join("/sys/class/net", netdev)
    for attr in ("ifindex", "address"):
        host_val = _read_sysfs_text(os.path.join(host_net, attr))
        local_val = _read_sysfs_text(os.path.join(local_net, attr))
        if host_val is None or local_val is None or host_val != local_val:
            return False
    return True


def query_ethtool_capabilities(
    netdev: str, sysfs_class_root: str = "/sys/class", device: str | None = None
) -> tuple[float | None, int | None]:
    """Query supported max rate (bits/s) and lane width for a Linux netdev via ETHTOOL_GLINKSETTINGS."""
    if not sys.platform.startswith("linux") or fcntl is None or not netdev:
        return None, None
    if not _netdev_in_local_netns(netdev, sysfs_class_root, device):
        return None, None

    ifname = netdev.encode("ascii", errors="ignore")[: IFNAMSIZ - 1].ljust(IFNAMSIZ, b"\x00")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            # Step 1: handshake with link_mode_masks_nwords=0 to learn mask length (-nwords).
            probe = array.array("B", struct.pack(ETHTOOL_LINK_SETTINGS_HEADER_FMT, ETHTOOL_GLINKSETTINGS, *([0] * 20)))
            ifr = bytearray((ifname + struct.pack("P", probe.buffer_info()[0])).ljust(IFREQ_SIZE, b"\x00"))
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
            ifr = bytearray((ifname + struct.pack("P", buf.buffer_info()[0])).ljust(IFREQ_SIZE, b"\x00"))
            fcntl.ioctl(sock.fileno(), SIOCETHTOOL, ifr)
            raw = buf.tobytes()
            supported = list(struct.unpack_from(f"={nwords}I", raw, ETHTOOL_LINK_SETTINGS_HEADER_SIZE))
            return decode_ethtool_supported_modes(supported)
    except OSError as e:
        if e.errno in TRANSIENT_ERRNOS:
            raise TransientLookupError(f"netdev {netdev} not available: {e}") from e
        return None, None


def parse_portinfo_payload(payload: bytes) -> tuple[float | None, int | None]:
    """Decode (max_rate_bps, max_width) from a 64-byte IBTA PortInfo MAD attribute."""
    if len(payload) < IB_PORTINFO_SIZE:
        return None, None

    # IBTA PortInfo bit offsets (big-endian, matching libibmad/fields.c):
    #   LinkWidthSupported:     bit 240 (8 bits) -> byte 30
    #   LinkSpeedSupported:     bit 256 (4 bits) -> byte 32 upper nibble
    #   LinkSpeedExtSupported2: bit 451 (2 bits) -> byte 56 bits 4..3
    #   LinkSpeedExtSupported:  bit 500 (4 bits) -> byte 62 lower nibble
    width_mask = payload[30]
    speed_mask = (payload[32] >> 4) & 0x0F
    speed_ext2_mask = (payload[56] >> 3) & 0x03
    speed_ext_mask = payload[62] & 0x0F

    widths = [lanes for bit, lanes in IB_WIDTH_BITS if width_mask & bit]
    speeds = [
        *(bps for bit, bps in IB_SPEED_BITS if speed_mask & bit),
        *(bps for bit, bps in IB_SPEED_EXT_BITS if speed_ext_mask & bit),
        *(bps for bit, bps in IB_SPEED_EXT2_BITS if speed_ext2_mask & bit),
    ]

    max_width = max(widths) if widths else None
    max_rate = max(speeds) * max_width if (speeds and max_width is not None) else None
    return max_rate, max_width


def _find_umad_device(device: str, port: str, sysfs_class_root: str = "/sys/class") -> str | None:
    """Locate the `/dev/infiniband/umadN` char device matching `(device, port)`.

    `sysfs_class_root` comes from the check's sysfs base path so a containerized
    Agent reading `/host/sys/class/infiniband` resolves umads through
    `/host/sys/class/infiniband_mad` instead of the container's own (network
    namespace) view.
    """
    for umad_sysfs in sorted(glob.glob(os.path.join(sysfs_class_root, "infiniband_mad", "umad*"))):
        try:
            with open(os.path.join(umad_sysfs, "ibdev")) as f:
                ibdev = f.read().strip()
            with open(os.path.join(umad_sysfs, "port")) as f:
                umad_port = f.read().strip()
        except OSError:
            continue
        if ibdev == device and umad_port == port:
            return os.path.join("/dev/infiniband", os.path.basename(umad_sysfs))
    return None


def query_umad_portinfo_capabilities(
    device: str, port: str, sysfs_class_root: str = "/sys/class"
) -> tuple[float | None, int | None]:
    """Query local InfiniBand PortInfo directly via `/dev/infiniband/umad*` (zero-hop DR SMP)."""
    if not sys.platform.startswith("linux") or fcntl is None:
        return None, None

    try:
        port_num = int(port)
    except ValueError:
        return None, None

    umad_path = _find_umad_device(device, port, sysfs_class_root)
    if umad_path is None:
        # ib_umad registers its devices after the RDMA driver, so they can be missing
        # for a while after the driver loads.
        raise TransientLookupError(f"no umad device for {device} port {port}")

    fd: int | None = None
    agent_id: int | None = None
    try:
        fd = os.open(umad_path, os.O_RDWR)
        fcntl.ioctl(fd, IB_USER_MAD_ENABLE_PKEY)

        reg = bytearray(struct.pack(IB_USER_MAD_REG_REQ2_FMT, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, b"\x00\x00\x00"))
        fcntl.ioctl(fd, IB_USER_MAD_REGISTER_AGENT2, reg)
        agent_id = struct.unpack_from("=I", reg, 0)[0]

        # Build zero-hop Directed Route SMP SubnGet(PortInfo) for the local port.
        mad = bytearray(IB_MAD_SIZE)
        struct.pack_into(
            "!BBBBHBBQHHII",
            mad,
            0,
            1,  # base_version
            IB_MGMT_CLASS_SUBN_DIRECTED_ROUTE,
            1,  # class_version
            IB_MGMT_METHOD_GET,
            0,  # status
            0,  # hop_ptr
            0,  # hop_cnt (0 = local node)
            1,  # tid
            IB_SMP_ATTR_PORT_INFO,
            0,  # resv
            port_num,  # attr_mod
            0,  # mkey (upper 32 bits)
        )
        mad[32:34] = IB_LID_PERMISSIVE
        mad[34:36] = IB_LID_PERMISSIVE

        hdr = struct.pack(
            IB_USER_MAD_HDR_FMT,
            agent_id,
            0,  # status
            UMAD_TIMEOUT_MS,
            0,  # retries
            IB_MAD_SIZE,
            b"\x00\x00\x00\x00",  # qpn 0 (SMI)
            b"\x00\x00\x00\x00",  # qkey
            IB_LID_PERMISSIVE,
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
        os.write(fd, hdr + mad)

        # Use poll() instead of select() so descriptors >= 1024 (FD_SETSIZE) do not
        # raise ValueError and abort counter collection on a busy Agent.
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        if not poller.poll(UMAD_TIMEOUT_MS):
            # A port without SMI rejects the send with EINVAL right away, so a
            # missing response means the local SMA was busy, not unsupported.
            raise TransientLookupError(f"no PortInfo response from {umad_path}")

        resp = os.read(fd, IB_USER_MAD_HDR_SIZE + IB_MAD_SIZE)
        if len(resp) < IB_USER_MAD_HDR_SIZE:
            return None, None

        resp_status = struct.unpack_from("=I", resp, 4)[0]
        if resp_status == errno.ETIMEDOUT:
            raise TransientLookupError(f"no PortInfo response from {umad_path}")
        if resp_status != 0 or len(resp) < IB_USER_MAD_HDR_SIZE + IB_PORTINFO_OFFSET + IB_PORTINFO_SIZE:
            return None, None

        # A delivered MAD can still be an error response: the umad header status
        # only covers kernel transport. Validate this is a SubnGetResp for PortInfo
        # and carries no SMP status bits (except the direction bit) before decoding.
        mad_data = resp[IB_USER_MAD_HDR_SIZE:]
        if mad_data[3] != IB_MGMT_METHOD_GET_RESP:
            return None, None
        if struct.unpack_from("!H", mad_data, 4)[0] & ~IB_SMP_STATUS_DIRECTION_MASK:
            return None, None

        return parse_portinfo_payload(mad_data[IB_PORTINFO_OFFSET : IB_PORTINFO_OFFSET + IB_PORTINFO_SIZE])
    except OSError as e:
        # EACCES (root-only umad nodes) and EINVAL (no SMI, as on SR-IOV VFs) are
        # permanent; only a device that is not there yet is worth retrying.
        if e.errno in TRANSIENT_ERRNOS:
            raise TransientLookupError(f"{umad_path} not available: {e}") from e
        return None, None
    finally:
        if fd is not None:
            if agent_id is not None:
                try:
                    fcntl.ioctl(fd, IB_USER_MAD_UNREGISTER_AGENT, struct.pack("=I", agent_id))
                except OSError:
                    pass
            os.close(fd)


def query_port_max_capabilities(
    device: str,
    port: str,
    link_layer: str | None,
    netdev: str | None,
    sysfs_class_root: str = "/sys/class",
) -> tuple[float | None, int | None]:
    """Auto-detect (max_rate_bps, max_width) for an RDMA/InfiniBand port without user config.

    For native InfiniBand ports, queries local PortInfo directly via
    `/dev/infiniband/umad*` (requires UMAD access and an SMI-capable physical
    function). For ports backed by a netdev, queries supported link modes via
    ETHTOOL_GLINKSETTINGS (unprivileged).

    Returns (None, None) when the capabilities can never be read on this port,
    and raises `TransientLookupError` when every source failed but at least one
    might succeed later, so the caller can retry instead of caching the miss.
    """
    lookups = []
    if link_layer == "infiniband":
        lookups.append(partial(query_umad_portinfo_capabilities, device, port, sysfs_class_root))
    if netdev:
        lookups.append(partial(query_ethtool_capabilities, netdev, sysfs_class_root, device))

    # A RoCE port whose netdev is not bound yet has no gid_attrs/ndevs entry.
    transient: TransientLookupError | None = (
        TransientLookupError(f"no netdev bound to {device} port {port}")
        if link_layer == "ethernet" and not netdev
        else None
    )
    for lookup in lookups:
        try:
            rate_max, width_max = lookup()
        except TransientLookupError as e:
            transient = e
            continue
        if rate_max is not None or width_max is not None:
            return rate_max, width_max

    if transient is not None:
        raise transient
    return None, None
