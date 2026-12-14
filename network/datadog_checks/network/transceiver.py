# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

"""
Read transceiver (pluggable optical module) health data from the module EEPROM,
the equivalent of `ethtool -m`.

Values are parsed from the SFF-8636 (QSFP+/QSFP28) and CMIS (QSFP-DD/OSFP/
DSFP/QSFP112) diagnostics memory maps, following the layouts and unit
conversions of upstream ethtool (qsfp.c/cmis.c): temperature raw/256 degrees C,
voltage raw/10000 V, laser bias raw/500 mA and optical power raw/10000 mW.

Module EEPROM pages are read through the ethtool generic netlink API
(ETHTOOL_MSG_MODULE_EEPROM_GET), which mlx5 exposes for CMIS modules on
ConnectX-6/7 ports; the kernel itself falls back to the legacy
ETHTOOL_GMODULEEEPROM ioctl for drivers that only implement it. When the
ethtool netlink family is missing entirely (kernels < 5.10), the reader falls
back to issuing the legacy ioctl itself for SFF-8636 style modules.
"""

try:
    import fcntl
except ImportError:
    fcntl = None

import re
import socket
import struct

from . import ethtool

# Module EEPROM page size in bytes; a page has a lower half (offset 0-127) and
# an upper half (offset 0x80-0xFF) selected by `page` and, for CMIS, `bank`.
PAGE_SIZE = 0x80

# SFF-8024 identifiers of the supported module memory maps
SFF8636_MODULES = {0x0C: 'QSFP', 0x0D: 'QSFP+', 0x11: 'QSFP28'}
CMIS_MODULES = {
    0x18: 'QSFP-DD',
    0x19: 'OSFP',
    0x1B: 'DSFP',
    0x1E: 'QSFP-CMIS',
    0x1F: 'SFP-DD-CMIS',
    0x20: 'SFP-CMIS',
}

# netlink constants (see include/uapi/linux/{netlink.h,genetlink.h,ethtool_netlink_generated.h})
NETLINK_GENERIC = 16
GENL_ID_CTRL = 0x10
NLMSG_ERROR = 0x2
NLM_F_REQUEST = 0x01
NLA_F_NESTED = 0x8000
NLA_TYPE_MASK = 0x3FFF
CTRL_CMD_GETFAMILY = 3
CTRL_ATTR_FAMILY_ID = 1
CTRL_ATTR_FAMILY_NAME = 2
ETHTOOL_GENL_NAME = 'ethtool'
ETHTOOL_GENL_VERSION = 1
ETHTOOL_MSG_MODULE_EEPROM_GET = 31
ETHTOOL_MSG_MODULE_EEPROM_GET_REPLY = 32
ETHTOOL_A_HEADER_DEV_NAME = 2
ETHTOOL_A_MODULE_EEPROM_HEADER = 1
ETHTOOL_A_MODULE_EEPROM_OFFSET = 2
ETHTOOL_A_MODULE_EEPROM_LENGTH = 3
ETHTOOL_A_MODULE_EEPROM_PAGE = 4
ETHTOOL_A_MODULE_EEPROM_BANK = 5
ETHTOOL_A_MODULE_EEPROM_I2C_ADDRESS = 6
ETHTOOL_A_MODULE_EEPROM_DATA = 7
NETLINK_BUFFER_SIZE = 4096
NETLINK_TIMEOUT = 2.0

# SFF-8636 lower page (flat page-relative) offsets
SFF8636_STATUS_2_OFFSET = 0x02
SFF8636_STATUS_FLAT_MEMORY = 0x04
SFF8636_TEMP_OFFSET = 0x16
SFF8636_VCC_OFFSET = 0x1A
SFF8636_RX_PWR_OFFSET = 0x22
SFF8636_TX_BIAS_OFFSET = 0x2A
SFF8636_TX_PWR_OFFSET = 0x32
SFF8636_NUM_LANES = 4

# SFF-8636 upper page 03h offsets, relative to the start of the page
SFF8636_PAGE03_TEMP_THRESHOLDS = 0x00
SFF8636_PAGE03_VCC_THRESHOLDS = 0x10
SFF8636_PAGE03_RX_PWR_THRESHOLDS = 0x30
SFF8636_PAGE03_TX_BIAS_THRESHOLDS = 0x38
SFF8636_PAGE03_TX_PWR_THRESHOLDS = 0x40

# CMIS lower page offsets
CMIS_MEMORY_MODEL_OFFSET = 0x02
CMIS_MEMORY_MODEL_FLAT = 0x80
CMIS_TEMP_OFFSET = 0x0E
CMIS_VCC_OFFSET = 0x10

# CMIS upper page offsets, relative to the start of the page
CMIS_PAGE01_BANKS_ADVER = 0x0E
CMIS_BANKS_SUPPORTED_MASK = 0x03
CMIS_PAGE01_CHAN_ADVER = 0x20
CMIS_TX_BIAS_MON_MASK = 0x01
CMIS_TX_PWR_MON_MASK = 0x02
CMIS_RX_PWR_MON_MASK = 0x04
CMIS_TX_BIAS_MUL_MASK = 0x18
CMIS_PAGE02_TEMP_THRESHOLDS = 0x00
CMIS_PAGE02_VCC_THRESHOLDS = 0x08
CMIS_PAGE02_TX_PWR_THRESHOLDS = 0x30
CMIS_PAGE02_TX_BIAS_THRESHOLDS = 0x38
CMIS_PAGE02_RX_PWR_THRESHOLDS = 0x40
CMIS_PAGE11_TX_PWR_OFFSET = 0x1A
CMIS_PAGE11_TX_BIAS_OFFSET = 0x2A
CMIS_PAGE11_RX_PWR_OFFSET = 0x3A
CMIS_LANES_PER_BANK = 8

# unit conversions shared by SFF-8636 and CMIS monitors and thresholds
TEMP_SCALE = 1.0 / 256.0  # degrees Celsius
VOLTAGE_SCALE = 1.0 / 10000.0  # volts
TX_BIAS_SCALE = 1.0 / 500.0  # milliamps
POWER_SCALE = 1.0 / 10000.0  # milliwatts

# 0xFFFF marks an unimplemented threshold value
UNIMPLEMENTED = 0xFFFF

TAG_VALUE_SANITIZER = re.compile(r'[^a-zA-Z0-9_.\-]')


class ModuleEEPROMError(Exception):
    """The ethtool module EEPROM query failed."""


def _u16(buf, offset):
    return struct.unpack_from('>H', buf, offset)[0]


def _s16(buf, offset):
    return struct.unpack_from('>h', buf, offset)[0]


def _ascii(buf, offset, length):
    """
    Decode a space-padded ASCII field (vendor name, part number or serial number)
    and sanitize it for use as a tag value. Returns None when the field is empty.
    """
    value = buf[offset : offset + length].decode('ascii', errors='replace').strip(' \x00')
    value = TAG_VALUE_SANITIZER.sub('_', value)
    return value or None


def _read_thresholds(buf, offset, scale, signed=False):
    """
    Read the four vendor alarm/warning thresholds of one quantity from a page
    buffer: high alarm, low alarm, high warning and low warning, each a 16-bit
    big-endian value. 0xFFFF means the module does not implement the threshold.
    Returns None when none of them is implemented.
    """
    thresholds = {}
    for name, i in (('high_alarm', 0), ('low_alarm', 1), ('high_warning', 2), ('low_warning', 3)):
        raw = _u16(buf, offset + 2 * i)
        if raw == UNIMPLEMENTED:
            thresholds[name] = None
        elif signed:
            thresholds[name] = _s16(buf, offset + 2 * i) * scale
        else:
            thresholds[name] = raw * scale
    if all(value is None for value in thresholds.values()):
        return None
    return thresholds


def evaluate_thresholds(value, thresholds):
    """
    Compare `value` against the module thresholds: returns (alarm, warning)
    booleans, or None when the thresholds are unknown so no flag is submitted.
    """
    if value is None or not thresholds:
        return None
    high_alarm, low_alarm = thresholds.get('high_alarm'), thresholds.get('low_alarm')
    high_warning, low_warning = thresholds.get('high_warning'), thresholds.get('low_warning')
    alarm = (high_alarm is not None and value > high_alarm) or (low_alarm is not None and value < low_alarm)
    warning = (high_warning is not None and value > high_warning) or (low_warning is not None and value < low_warning)
    return alarm, warning


class TransceiverData:
    """
    Parsed monitoring data of one transceiver module, with values converted to
    physical units and the vendor alarm/warning thresholds.
    """

    def __init__(self, module_type):
        self.module_type = module_type
        self.vendor = None
        self.part_number = None
        self.serial = None
        self.temperature = None  # degrees Celsius
        self.voltage = None  # volts
        # lane number -> {'tx_bias' (mA), 'tx_power' (mW), 'rx_power' (mW)}
        self.lanes = {}
        # quantity -> {'high_alarm', 'low_alarm', 'high_warning', 'low_warning'}
        self.thresholds = {}


def _pack_nla(attr_type, payload):
    """Pack a netlink attribute: u16 total length, u16 type, payload, padded to 4 bytes."""
    padding = (-len(payload)) % 4
    return struct.pack('HH', 4 + len(payload), attr_type) + payload + b'\x00' * padding


def _iter_nlas(data, offset, end):
    """Iterate the netlink attributes between `offset` and `end`."""
    while offset + 4 <= end:
        nla_len, nla_type = struct.unpack_from('HH', data, offset)
        if nla_len < 4 or offset + nla_len > end:
            return
        yield nla_type & NLA_TYPE_MASK, data[offset + 4 : offset + nla_len]
        offset = (offset + nla_len + 3) & ~3


class ModuleEEPROMReader:
    """
    Reads transceiver module EEPROM pages for network interfaces.

    Uses the ethtool generic netlink API when the kernel provides it, which
    supports CMIS modules (QSFP-DD/OSFP/QSFP112) on drivers like mlx5, and
    falls back to the legacy ETHTOOL_GMODULEEEPROM ioctl (SFF-8472/SFF-8636
    style modules) when it does not.

    One reader holds the sockets and can be reused for several interfaces
    during a check run; close it once done.
    """

    def __init__(self, log, timeout=NETLINK_TIMEOUT):
        self._log = log
        self._timeout = timeout
        self._netlink_socket = None
        self._ethtool_family_id = None
        self._netlink_unavailable = False
        self._ioctl_socket = None
        # iface -> EEPROM length returned by ETHTOOL_GMODULEINFO
        self._module_eeprom_len = {}
        self._seq = 0

    def read_page(self, iface, page=0, bank=0, offset=PAGE_SIZE, length=PAGE_SIZE, i2c_address=0x50):
        """
        Read up to `length` bytes of the module EEPROM: page 0 at offset 0 is
        the lower half page, page 0 or any upper page at offset 0x80 the upper
        half, and `bank` selects the lane bank (CMIS page 0x11 only). Returns
        None when the read fails, for example when the port has no module.
        """
        try:
            if self._ensure_netlink():
                return self._netlink_read(iface, page, bank, offset, length, i2c_address)
            return self._ioctl_read(iface, page, offset, length)
        except (ModuleEEPROMError, OSError, struct.error) as error:
            self._log.debug("Unable to read the module EEPROM of %s (page 0x%x): %s", iface, page, error)
            return None

    def close(self):
        if self._netlink_socket is not None:
            self._netlink_socket.close()
            self._netlink_socket = None
        if self._ioctl_socket is not None:
            self._ioctl_socket.close()
            self._ioctl_socket = None

    def _ensure_netlink(self):
        """
        Open the netlink socket and resolve the ethtool family id. Returns False
        (once) when the kernel has no ethtool netlink family, leaving the legacy
        ioctl path.
        """
        if self._ethtool_family_id is not None:
            return True
        if self._netlink_unavailable:
            return False
        try:
            sckt = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_GENERIC)
        except (AttributeError, OSError) as error:
            self._log.debug("netlink generic sockets unavailable: %s", error)
            self._netlink_unavailable = True
            return False
        try:
            sckt.settimeout(self._timeout)
            self._ethtool_family_id = self._resolve_ethtool_family(sckt)
        except (ModuleEEPROMError, OSError) as error:
            sckt.close()
            self._netlink_unavailable = True
            self._log.debug("ethtool netlink family unavailable: %s", error)
            return False
        self._netlink_socket = sckt
        return True

    def _resolve_ethtool_family(self, sckt):
        """Resolve the netlink generic family id of "ethtool" via the nlctrl family."""
        self._seq += 1
        attrs = _pack_nla(CTRL_ATTR_FAMILY_NAME, ETHTOOL_GENL_NAME.encode('ascii') + b'\x00')
        genl = struct.pack('BBH', CTRL_CMD_GETFAMILY, ETHTOOL_GENL_VERSION, 0)
        message = struct.pack('IHHII', 16 + 4 + len(genl) + len(attrs), GENL_ID_CTRL, NLM_F_REQUEST, self._seq, 0)
        sckt.sendto(message + genl + attrs, (0, 0))
        reply = sckt.recv(NETLINK_BUFFER_SIZE)
        self._check_netlink_error(reply)
        for nla_type, nla_value in _iter_nlas(reply, 20, len(reply)):
            if nla_type == CTRL_ATTR_FAMILY_ID and len(nla_value) >= 2:
                return struct.unpack_from('H', nla_value)[0]
        raise ModuleEEPROMError('no family id in the nlctrl reply')

    def _netlink_read(self, iface, page, bank, offset, length, i2c_address):
        header = _pack_nla(
            ETHTOOL_A_MODULE_EEPROM_HEADER | NLA_F_NESTED,
            _pack_nla(ETHTOOL_A_HEADER_DEV_NAME, iface.encode('utf-8') + b'\x00'),
        )
        attrs = (
            header
            + _pack_nla(ETHTOOL_A_MODULE_EEPROM_OFFSET, struct.pack('I', offset))
            + _pack_nla(ETHTOOL_A_MODULE_EEPROM_LENGTH, struct.pack('I', length))
            + _pack_nla(ETHTOOL_A_MODULE_EEPROM_PAGE, struct.pack('B', page))
            + _pack_nla(ETHTOOL_A_MODULE_EEPROM_BANK, struct.pack('B', bank))
            + _pack_nla(ETHTOOL_A_MODULE_EEPROM_I2C_ADDRESS, struct.pack('B', i2c_address))
        )
        self._seq += 1
        genl = struct.pack('BBH', ETHTOOL_MSG_MODULE_EEPROM_GET, ETHTOOL_GENL_VERSION, 0)
        message = struct.pack(
            'IHHII', 16 + 4 + len(genl) + len(attrs), self._ethtool_family_id, NLM_F_REQUEST, self._seq, 0
        )
        self._netlink_socket.sendto(message + genl + attrs, (0, 0))
        reply = self._netlink_socket.recv(NETLINK_BUFFER_SIZE)
        self._check_netlink_error(reply)
        for nla_type, nla_value in _iter_nlas(reply, 20, len(reply)):
            if nla_type == ETHTOOL_A_MODULE_EEPROM_DATA:
                return nla_value[:length]
        raise ModuleEEPROMError('no module EEPROM data in the ethtool netlink reply')

    def _check_netlink_error(self, reply):
        msg_len, msg_type = struct.unpack_from('IHH', reply, 0)[:2]
        if msg_type == NLMSG_ERROR:
            (error,) = struct.unpack_from('i', reply, 16)
            raise ModuleEEPROMError('ethtool netlink returned error {}'.format(error))

    def _ioctl_read(self, iface, page, offset, length):
        """
        Read through the legacy ETHTOOL_GMODULEEEPROM ioctl, which addresses the
        pages flat: each upper page `n` lives at flat offset `n * 128 + 0x80`, as
        the kernel netlink API maps them. The legacy ioctl only supports
        SFF-8472/SFF-8636 style modules, and no bank selection.
        """
        if fcntl is None:
            return None
        if self._ioctl_socket is None:
            self._ioctl_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, 0)
        eeprom_len = self._module_eeprom_len.get(iface)
        if eeprom_len is None:
            eeprom_len = ethtool.get_ethtool_module_info(iface, self._ioctl_socket)
            if eeprom_len is None:
                return None
            self._module_eeprom_len[iface] = eeprom_len
        flat_offset = page * PAGE_SIZE + offset
        if flat_offset + length > eeprom_len:
            return None
        return ethtool.read_ethtool_module_eeprom(iface, self._ioctl_socket, flat_offset, length)


def get_transceiver_data(iface, reader):
    """
    Collect the transceiver module health data of `iface`, or None when the port
    has no module, the module cannot be read or its identifier is not supported.
    """
    lower = reader.read_page(iface, page=0, offset=0, length=PAGE_SIZE)
    if lower is None or len(lower) < PAGE_SIZE or lower[0] == 0:
        return None
    module_id = lower[0]
    if module_id in SFF8636_MODULES:
        return _get_sff8636_data(reader, iface, lower)
    if module_id in CMIS_MODULES:
        return _get_cmis_data(reader, iface, lower)
    reader._log.debug("Unsupported transceiver module 0x%02x on interface %s", module_id, iface)
    return None


def _read_upper_page(reader, iface, page, bank=0):
    data = reader.read_page(iface, page=page, bank=bank, offset=PAGE_SIZE, length=PAGE_SIZE)
    if data is None or len(data) < PAGE_SIZE:
        return None
    return data


def _get_sff8636_data(reader, iface, lower):
    """Parse the SFF-8636 (QSFP+/QSFP28) diagnostics memory map."""
    log = reader._log
    data = TransceiverData(SFF8636_MODULES[lower[0]])

    # vendor fields live in the upper half of page 00h
    page00 = _read_upper_page(reader, iface, 0)
    if page00 is not None:
        data.vendor = _ascii(page00, 0x14, 16)  # window offset 0x94
        data.part_number = _ascii(page00, 0x28, 16)  # window offset 0xA8
        data.serial = _ascii(page00, 0x44, 16)  # window offset 0xC4

    # a temperature reading of 0 or 0xFFFF means the module has no diagnostics
    temp_raw = _u16(lower, SFF8636_TEMP_OFFSET)
    if temp_raw in (0, UNIMPLEMENTED):
        log.debug("Transceiver module reports no diagnostics data")
        return data

    data.temperature = _s16(lower, SFF8636_TEMP_OFFSET) * TEMP_SCALE
    data.voltage = _u16(lower, SFF8636_VCC_OFFSET) * VOLTAGE_SCALE
    lanes = {}
    for lane in range(SFF8636_NUM_LANES):
        offset = 2 * lane
        lanes[lane + 1] = {
            'rx_power': _u16(lower, SFF8636_RX_PWR_OFFSET + offset) * POWER_SCALE,
            'tx_bias': _u16(lower, SFF8636_TX_BIAS_OFFSET + offset) * TX_BIAS_SCALE,
            'tx_power': _u16(lower, SFF8636_TX_PWR_OFFSET + offset) * POWER_SCALE,
        }
    data.lanes = lanes

    # the thresholds live in upper page 03h, only present when the module
    # implements paging (the flat-memory status bit is not set)
    if not lower[SFF8636_STATUS_2_OFFSET] & SFF8636_STATUS_FLAT_MEMORY:
        page03 = _read_upper_page(reader, iface, 3)
        if page03 is not None:
            data.thresholds = {
                'temperature': _read_thresholds(page03, SFF8636_PAGE03_TEMP_THRESHOLDS, TEMP_SCALE, signed=True),
                'voltage': _read_thresholds(page03, SFF8636_PAGE03_VCC_THRESHOLDS, VOLTAGE_SCALE),
                'rx_power': _read_thresholds(page03, SFF8636_PAGE03_RX_PWR_THRESHOLDS, POWER_SCALE),
                'tx_bias': _read_thresholds(page03, SFF8636_PAGE03_TX_BIAS_THRESHOLDS, TX_BIAS_SCALE),
                'tx_power': _read_thresholds(page03, SFF8636_PAGE03_TX_PWR_THRESHOLDS, POWER_SCALE),
            }
    return data


def _get_cmis_data(reader, iface, lower):
    """Parse the CMIS (QSFP-DD/OSFP/DSFP/QSFP112) diagnostics memory map."""
    log = reader._log
    data = TransceiverData(CMIS_MODULES[lower[0]])

    # vendor fields live in the upper half of page 00h
    page00 = _read_upper_page(reader, iface, 0)
    if page00 is not None:
        data.vendor = _ascii(page00, 0x01, 16)  # window offset 0x81
        data.part_number = _ascii(page00, 0x14, 16)  # window offset 0x94
        data.serial = _ascii(page00, 0x26, 16)  # window offset 0xA6

    data.temperature = _s16(lower, CMIS_TEMP_OFFSET) * TEMP_SCALE
    data.voltage = _u16(lower, CMIS_VCC_OFFSET) * VOLTAGE_SCALE

    # pages 01h/02h/11h only exist when the module implements paging
    if lower[CMIS_MEMORY_MODEL_OFFSET] & CMIS_MEMORY_MODEL_FLAT:
        log.debug("Transceiver module has a flat memory model, no lane data or thresholds")
        return data

    page01 = _read_upper_page(reader, iface, 1)
    if page01 is None:
        return data
    adver = page01[CMIS_PAGE01_CHAN_ADVER]
    bias_multiplier = {0x00: 1, 0x08: 2, 0x10: 4}.get(adver & CMIS_TX_BIAS_MUL_MASK, 1)

    page02 = _read_upper_page(reader, iface, 2)
    if page02 is not None:
        data.thresholds = {
            'temperature': _read_thresholds(page02, CMIS_PAGE02_TEMP_THRESHOLDS, TEMP_SCALE, signed=True),
            'voltage': _read_thresholds(page02, CMIS_PAGE02_VCC_THRESHOLDS, VOLTAGE_SCALE),
            'tx_power': _read_thresholds(page02, CMIS_PAGE02_TX_PWR_THRESHOLDS, POWER_SCALE),
            'tx_bias': _read_thresholds(page02, CMIS_PAGE02_TX_BIAS_THRESHOLDS, bias_multiplier * TX_BIAS_SCALE),
            'rx_power': _read_thresholds(page02, CMIS_PAGE02_RX_PWR_THRESHOLDS, POWER_SCALE),
        }

    num_banks = {0x00: 1, 0x01: 2, 0x02: 4}.get(page01[CMIS_PAGE01_BANKS_ADVER] & CMIS_BANKS_SUPPORTED_MASK, 1)
    lanes = {}
    for bank in range(num_banks):
        page11 = _read_upper_page(reader, iface, 0x11, bank=bank)
        if page11 is None:
            continue
        for lane_in_bank in range(CMIS_LANES_PER_BANK):
            lane = bank * CMIS_LANES_PER_BANK + lane_in_bank + 1
            lane_data = {}
            if adver & CMIS_TX_PWR_MON_MASK:
                lane_data['tx_power'] = _u16(page11, CMIS_PAGE11_TX_PWR_OFFSET + 2 * lane_in_bank) * POWER_SCALE
            if adver & CMIS_TX_BIAS_MON_MASK:
                lane_data['tx_bias'] = (
                    _u16(page11, CMIS_PAGE11_TX_BIAS_OFFSET + 2 * lane_in_bank) * bias_multiplier * TX_BIAS_SCALE
                )
            if adver & CMIS_RX_PWR_MON_MASK:
                lane_data['rx_power'] = _u16(page11, CMIS_PAGE11_RX_PWR_OFFSET + 2 * lane_in_bank) * POWER_SCALE
            if lane_data:
                lanes[lane] = lane_data
    data.lanes = lanes
    return data
