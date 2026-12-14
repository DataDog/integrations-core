# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import logging
import struct

import mock
import pytest

from datadog_checks.network import transceiver
from datadog_checks.network.check_linux import LinuxNetwork
from datadog_checks.network.transceiver import ModuleEEPROMReader, TransceiverData, evaluate_thresholds


class FakeReader:
    """ModuleEEPROMReader stand-in serving canned EEPROM pages."""

    def __init__(self, pages):
        # 'lower' is the lower half of page 0, (page, bank) entries are upper halves
        self.pages = pages
        self._log = logging.getLogger(__name__)
        self.requests = []

    def read_page(self, iface, page=0, bank=0, offset=0x80, length=0x80, i2c_address=0x50):
        self.requests.append((iface, page, bank, offset))
        if offset == 0:
            return self.pages.get('lower')
        return self.pages.get((page, bank))


class FakeNetlinkSocket:
    def __init__(self, reply):
        self.reply = reply
        self.sent = None

    def sendto(self, message, address):
        self.sent = message

    def recv(self, size):
        return self.reply

    def close(self):
        pass


def pack_page(overrides):
    """A 128-byte EEPROM page of zeros with `offset -> bytes` overrides."""
    page = bytearray(0x80)
    for offset, value in overrides.items():
        page[offset : offset + len(value)] = value
    return bytes(page)


def u16(value):
    return struct.pack('>H', value)


def s16(value):
    return struct.pack('>h', value)


def ascii16(value):
    return value.encode('ascii').ljust(16)


def sff8636_pages():
    lower = pack_page(
        {
            0x00: b'\x11',  # QSFP28
            0x02: b'\x00',  # paged memory, page 03h present
            0x16: s16(int(42.5 * 256)),  # temperature
            0x1A: u16(33000),  # voltage, 3.3 V
            0x22: u16(5000),  # rx power lane 1, 0.5 mW
            0x24: u16(4000),
            0x26: u16(3000),
            0x28: u16(2000),
            0x2A: u16(30000),  # tx bias lane 1, 60 mA
            0x2C: u16(29000),
            0x2E: u16(28000),
            0x30: u16(27000),
            0x32: u16(8000),  # tx power lane 1, 0.8 mW
            0x34: u16(7000),
            0x36: u16(6000),
            0x38: u16(5000),
        }
    )
    page00 = pack_page(
        {
            0x14: ascii16('Mellanox'),  # vendor name, window offset 0x94
            0x28: ascii16('MMA1B00-C100D'),  # part number, window offset 0xA8
            0x44: ascii16('MT2112X00001'),  # serial, window offset 0xC4
        }
    )
    page03 = pack_page(
        {
            0x00: s16(75 * 256) + s16(-10 * 256) + s16(70 * 256) + s16(-5 * 256),  # temperature thresholds
            0x10: u16(36000) + u16(30000) + u16(35000) + u16(31000),  # voltage thresholds
            0x30: u16(20000) + u16(10) + u16(4500) + u16(100),  # rx power thresholds
            0x38: u16(40000) + u16(10) + u16(35000) + u16(100),  # tx bias thresholds
            0x40: u16(20000) + u16(100) + u16(18000) + u16(0xFFFF),  # tx power, low warning unimplemented
        }
    )
    return {'lower': lower, (0, 0): page00, (3, 0): page03}


def cmis_pages():
    lower = pack_page(
        {
            0x00: b'\x19',  # OSFP
            0x02: b'\x00',  # paged memory model
            0x0E: s16(45 * 256),  # temperature
            0x10: u16(32500),  # voltage, 3.25 V
        }
    )
    page00 = pack_page(
        {
            0x01: ascii16('NVIDIA'),  # vendor name, window offset 0x81
            0x14: ascii16('MMA1B00-C100D'),  # part number, window offset 0x94
            0x26: ascii16('MT2112X00002'),  # serial, window offset 0xA6
        }
    )
    page01 = pack_page(
        {
            0x0E: b'\x00',  # one bank of lanes
            0x20: b'\x07',  # tx bias, tx power and rx power monitoring, bias multiplier 1
        }
    )
    page02 = pack_page(
        {
            0x00: s16(80 * 256) + s16(-40 * 256) + s16(75 * 256) + s16(-35 * 256),  # temperature thresholds
            0x08: u16(36000) + u16(30000) + u16(35000) + u16(31000),  # voltage thresholds
            0x30: u16(20000) + u16(100) + u16(18000) + u16(100),  # tx power thresholds
            0x38: u16(40000) + u16(10) + u16(35000) + u16(100),  # tx bias thresholds
            0x40: u16(20000) + u16(10) + u16(18000) + u16(100),  # rx power thresholds
        }
    )
    page11 = bytearray(0x80)
    for lane in range(8):
        struct.pack_into('>H', page11, 0x1A + 2 * lane, 9000 + 100 * lane)  # tx power, 0.9 mW and up
        struct.pack_into('>H', page11, 0x2A + 2 * lane, 40000 + 100 * lane)  # tx bias, 80 mA and up
        struct.pack_into('>H', page11, 0x3A + 2 * lane, 5000 + 100 * lane)  # rx power, 0.5 mW and up
    return {
        'lower': lower,
        (0, 0): page00,
        (1, 0): page01,
        (2, 0): page02,
        (0x11, 0): bytes(page11),
    }


@pytest.mark.parametrize(
    'value,thresholds,expected',
    [
        (42.5, None, None),
        (42.5, {}, None),
        (76, {'high_alarm': 75, 'low_alarm': -10, 'high_warning': 70, 'low_warning': -5}, (True, True)),
        (72, {'high_alarm': 75, 'low_alarm': -10, 'high_warning': 70, 'low_warning': -5}, (False, True)),
        (42.5, {'high_alarm': 75, 'low_alarm': -10, 'high_warning': 70, 'low_warning': -5}, (False, False)),
        (-6, {'high_alarm': 75, 'low_alarm': -10, 'high_warning': 70, 'low_warning': -5}, (False, True)),
        (-11, {'high_alarm': 75, 'low_alarm': -10, 'high_warning': 70, 'low_warning': -5}, (True, True)),
        # unimplemented thresholds are ignored, the others still apply
        (72, {'high_alarm': None, 'low_alarm': None, 'high_warning': 70, 'low_warning': None}, (False, True)),
    ],
)
def test_evaluate_thresholds(value, thresholds, expected):
    assert evaluate_thresholds(value, thresholds) == expected


def test_get_transceiver_data_sff8636():
    data = transceiver.get_transceiver_data('eth0', FakeReader(sff8636_pages()))

    assert data.module_type == 'QSFP28'
    assert data.vendor == 'Mellanox'
    assert data.part_number == 'MMA1B00-C100D'
    assert data.serial == 'MT2112X00001'
    assert data.temperature == pytest.approx(42.5)
    assert data.voltage == pytest.approx(3.3)
    assert sorted(data.lanes) == [1, 2, 3, 4]
    assert data.lanes[1]['rx_power'] == pytest.approx(0.5)
    assert data.lanes[4]['rx_power'] == pytest.approx(0.2)
    assert data.lanes[1]['tx_bias'] == pytest.approx(60)
    assert data.lanes[4]['tx_bias'] == pytest.approx(54)
    assert data.lanes[1]['tx_power'] == pytest.approx(0.8)
    assert data.lanes[4]['tx_power'] == pytest.approx(0.5)
    assert data.thresholds['temperature'] == {
        'high_alarm': pytest.approx(75),
        'low_alarm': pytest.approx(-10),
        'high_warning': pytest.approx(70),
        'low_warning': pytest.approx(-5),
    }
    assert data.thresholds['voltage']['high_alarm'] == pytest.approx(3.6)
    assert data.thresholds['tx_power']['low_warning'] is None
    assert data.thresholds['tx_bias']['low_alarm'] == pytest.approx(0.02)


def test_get_transceiver_data_cmis():
    data = transceiver.get_transceiver_data('eth0', FakeReader(cmis_pages()))

    assert data.module_type == 'OSFP'
    assert data.vendor == 'NVIDIA'
    assert data.part_number == 'MMA1B00-C100D'
    assert data.serial == 'MT2112X00002'
    assert data.temperature == pytest.approx(45)
    assert data.voltage == pytest.approx(3.25)
    assert sorted(data.lanes) == list(range(1, 9))
    assert data.lanes[1]['tx_power'] == pytest.approx(0.9)
    assert data.lanes[8]['tx_power'] == pytest.approx(0.97)
    assert data.lanes[1]['tx_bias'] == pytest.approx(80)
    assert data.lanes[1]['rx_power'] == pytest.approx(0.5)
    assert data.thresholds['temperature']['low_alarm'] == pytest.approx(-40)
    assert data.thresholds['rx_power']['high_alarm'] == pytest.approx(2.0)


def test_get_transceiver_data_cmis_bias_multiplier():
    pages = cmis_pages()
    page01 = bytearray(pages[(1, 0)])
    page01[0x20] = 0x08 | 0x07  # bias multiplier 2 and all monitors advertised
    pages[(1, 0)] = bytes(page01)
    data = transceiver.get_transceiver_data('eth0', FakeReader(pages))

    assert data.lanes[1]['tx_bias'] == pytest.approx(160)
    assert data.thresholds['tx_bias']['high_alarm'] == pytest.approx(160)


def test_get_transceiver_data_no_module():
    pages = sff8636_pages()
    pages['lower'] = None
    assert transceiver.get_transceiver_data('eth0', FakeReader(pages)) is None

    pages['lower'] = bytearray(0x20)  # short read
    assert transceiver.get_transceiver_data('eth0', FakeReader(pages)) is None


def test_get_transceiver_data_unsupported_module():
    pages = sff8636_pages()
    pages['lower'] = pack_page({0x00: b'\x03'})  # SFP/SFP+ (SFF-8472), not supported
    assert transceiver.get_transceiver_data('eth0', FakeReader(pages)) is None


def test_get_transceiver_data_sff8636_no_diagnostics():
    # a temperature of 0 means the module does not implement diagnostics
    pages = sff8636_pages()
    pages['lower'] = pack_page({0x00: b'\x11', 0x02: b'\x00'})
    data = transceiver.get_transceiver_data('eth0', FakeReader(pages))

    assert data.vendor == 'Mellanox'
    assert data.temperature is None
    assert data.lanes == {}
    assert data.thresholds == {}


def test_get_transceiver_data_sff8636_flat_memory():
    # flat-memory modules have no page 03h, so no thresholds
    pages = sff8636_pages()
    pages['lower'] = pack_page({0x00: b'\x11', 0x02: b'\x04', 0x16: s16(int(42.5 * 256)), 0x1A: u16(33000)})
    data = transceiver.get_transceiver_data('eth0', FakeReader(pages))

    assert data.temperature == pytest.approx(42.5)
    assert data.thresholds == {}


def test_get_transceiver_data_cmis_flat_memory():
    # flat-memory CMIS modules only have page 00h: monitors, but no lane data
    pages = cmis_pages()
    pages['lower'] = pack_page({0x00: b'\x19', 0x02: b'\x80', 0x0E: s16(45 * 256), 0x10: u16(32500)})
    data = transceiver.get_transceiver_data('eth0', FakeReader(pages))

    assert data.temperature == pytest.approx(45)
    assert data.voltage == pytest.approx(3.25)
    assert data.lanes == {}
    assert data.thresholds == {}


def test_ascii_sanitized_as_tag_value():
    page = pack_page({0x14: b'Foo Bar+Baz\x00\x00\x00'})
    assert transceiver._ascii(page, 0x14, 14) == 'Foo_Bar_Baz'


def test_netlink_read_page():
    # reply: nlmsghdr(family id), genlmsghdr(GET_REPLY), nlas: header nest, data
    data = bytes(range(0x80))
    payload = transceiver._pack_nla(
        transceiver.ETHTOOL_A_MODULE_EEPROM_HEADER,
        transceiver._pack_nla(transceiver.ETHTOOL_A_HEADER_DEV_NAME, b'eth0\x00'),
    )
    payload += transceiver._pack_nla(transceiver.ETHTOOL_A_MODULE_EEPROM_DATA, data)
    reply = struct.pack('IHHII', 16 + 4 + len(payload), 0x20, 0, 1, 0)
    reply += struct.pack('BBH', transceiver.ETHTOOL_MSG_MODULE_EEPROM_GET_REPLY, 1, 0) + payload
    fake_socket = FakeNetlinkSocket(reply)

    reader = ModuleEEPROMReader(logging.getLogger(__name__))
    reader._ethtool_family_id = 0x20
    reader._netlink_socket = fake_socket
    assert reader.read_page('eth0', page=0x11, bank=1, offset=0x80, length=0x80) == data

    # the request targets the right interface, page, bank and offset
    request = fake_socket.sent
    assert struct.unpack_from('I', request, 0)[0] == len(request)
    assert request[16:20] == struct.pack('BBH', transceiver.ETHTOOL_MSG_MODULE_EEPROM_GET, 1, 0)
    attrs = dict(transceiver._iter_nlas(request, 20, len(request)))
    header = dict(transceiver._iter_nlas(attrs[transceiver.ETHTOOL_A_MODULE_EEPROM_HEADER], 0, len(attrs[1])))
    assert header[transceiver.ETHTOOL_A_HEADER_DEV_NAME].rstrip(b'\x00') == b'eth0'
    assert struct.unpack('I', attrs[transceiver.ETHTOOL_A_MODULE_EEPROM_OFFSET])[0] == 0x80
    assert struct.unpack('I', attrs[transceiver.ETHTOOL_A_MODULE_EEPROM_LENGTH])[0] == 0x80
    assert struct.unpack('B', attrs[transceiver.ETHTOOL_A_MODULE_EEPROM_PAGE])[0] == 0x11
    assert struct.unpack('B', attrs[transceiver.ETHTOOL_A_MODULE_EEPROM_BANK])[0] == 1
    assert struct.unpack('B', attrs[transceiver.ETHTOOL_A_MODULE_EEPROM_I2C_ADDRESS])[0] == 0x50


def test_netlink_resolve_ethtool_family():
    payload = transceiver._pack_nla(transceiver.CTRL_ATTR_FAMILY_ID, struct.pack('H', 22))
    reply = struct.pack('IHHII', 16 + 4 + len(payload), transceiver.GENL_ID_CTRL, 0, 1, 0)
    reply += struct.pack('BBH', transceiver.CTRL_CMD_GETFAMILY, 1, 0) + payload
    fake_socket = FakeNetlinkSocket(reply)

    reader = ModuleEEPROMReader(logging.getLogger(__name__))
    assert reader._resolve_ethtool_family(fake_socket) == 22
    assert struct.unpack_from('I', fake_socket.sent, 0)[0] == len(fake_socket.sent)


def test_netlink_read_page_error():
    # NLMSG_ERROR with -EIO: the port has no module
    reply = struct.pack('IHHII', 16 + 4, transceiver.NLMSG_ERROR, 0, 1, 0) + struct.pack('i', -5)
    reader = ModuleEEPROMReader(logging.getLogger(__name__))
    reader._ethtool_family_id = 0x20
    reader._netlink_socket = FakeNetlinkSocket(reply)

    assert reader.read_page('eth0') is None


@pytest.mark.parametrize(
    'pages,expected_type',
    [
        (sff8636_pages(), 'QSFP28'),
        (cmis_pages(), 'OSFP'),
    ],
)
def test_reader_falls_back_to_ioctl(pages, expected_type):
    # with no ethtool netlink family, the legacy ioctl path serves the pages
    reader = ModuleEEPROMReader(logging.getLogger(__name__))

    def ioctl_read(iface, page, offset, length):
        assert offset in (0, 0x80)
        if offset == 0:
            return pages['lower']
        page_map = {0: (0, 0), 3: (3, 0), 1: (1, 0), 2: (2, 0), 0x11: (0x11, 0)}
        return pages.get(page_map[page])

    with (
        mock.patch.object(reader, '_ensure_netlink', return_value=False),
        mock.patch.object(reader, '_ioctl_read', side_effect=ioctl_read),
    ):
        data = transceiver.get_transceiver_data('eth0', reader)
    assert data.module_type == expected_type


@pytest.fixture
def transceiver_data():
    data = transceiver.get_transceiver_data('eth0', FakeReader(sff8636_pages()))
    assert data is not None
    return data


@mock.patch('datadog_checks.network.network.Platform.is_bsd', return_value=False)
@mock.patch('datadog_checks.network.network.Platform.is_linux', return_value=True)
def test_submit_transceiver_metrics(is_linux, is_bsd, aggregator, check, transceiver_data):
    instance = {'collect_transceiver_metrics': True}
    check_instance = LinuxNetwork('network', {}, [instance])
    assert isinstance(check_instance, LinuxNetwork)

    with mock.patch(
        'datadog_checks.network.check_linux.transceiver.get_transceiver_data', return_value=transceiver_data
    ):
        reader = transceiver.ModuleEEPROMReader(check_instance.log)
        check_instance._handle_transceiver_stats('eth0', ['custom:tag'], reader)

    tags = [
        'custom:tag',
        'device:eth0',
        'module_type:QSFP28',
        'module_vendor:Mellanox',
        'module_part_number:MMA1B00-C100D',
        'module_serial:MT2112X00001',
    ]
    aggregator.assert_metric('system.net.transceiver.temperature', value=pytest.approx(42.5), tags=tags)
    aggregator.assert_metric('system.net.transceiver.temperature_warning', value=0, tags=tags)
    aggregator.assert_metric('system.net.transceiver.temperature_alarm', value=0, tags=tags)
    aggregator.assert_metric('system.net.transceiver.voltage', value=pytest.approx(3.3), tags=tags)
    for lane in range(1, 5):
        lane_tags = tags + ['lane:{}'.format(lane)]
        aggregator.assert_metric(
            'system.net.transceiver.tx_bias', value=pytest.approx(60 - 2 * (lane - 1)), tags=lane_tags
        )
        aggregator.assert_metric(
            'system.net.transceiver.rx_power', value=pytest.approx(0.5 - 0.1 * (lane - 1)), tags=lane_tags
        )
        aggregator.assert_metric(
            'system.net.transceiver.tx_power', value=pytest.approx(0.8 - 0.1 * (lane - 1)), tags=lane_tags
        )
        # lane 1 rx power (0.5 mW) is above the 0.45 mW high warning threshold
        aggregator.assert_metric('system.net.transceiver.rx_power_warning', value=int(lane == 1), tags=lane_tags)
        aggregator.assert_metric('system.net.transceiver.rx_power_alarm', value=0, tags=lane_tags)
        aggregator.assert_metric('system.net.transceiver.tx_bias_alarm', value=0, tags=lane_tags)
        aggregator.assert_metric('system.net.transceiver.tx_bias_warning', value=0, tags=lane_tags)
        aggregator.assert_metric('system.net.transceiver.tx_power_alarm', value=0, tags=lane_tags)
        aggregator.assert_metric('system.net.transceiver.tx_power_warning', value=0, tags=lane_tags)


@mock.patch('datadog_checks.network.network.Platform.is_bsd', return_value=False)
@mock.patch('datadog_checks.network.network.Platform.is_linux', return_value=True)
def test_submit_transceiver_metrics_threshold_crossing(is_linux, is_bsd, aggregator, check):
    instance = {'collect_transceiver_metrics': True}
    check_instance = LinuxNetwork('network', {}, [instance])

    data = TransceiverData('QSFP28')
    data.temperature = 76.0  # above the 75 C high alarm threshold
    data.thresholds = {
        'temperature': {'high_alarm': 75, 'low_alarm': -10, 'high_warning': 70, 'low_warning': -5},
        'tx_bias': {'high_alarm': 80, 'low_alarm': 10, 'high_warning': 70, 'low_warning': 20},
    }
    data.lanes = {1: {'tx_bias': 85.0}}  # above the 80 mA high alarm threshold

    with mock.patch('datadog_checks.network.check_linux.transceiver.get_transceiver_data', return_value=data):
        reader = transceiver.ModuleEEPROMReader(check_instance.log)
        check_instance._handle_transceiver_stats('eth0', [], reader)

    aggregator.assert_metric('system.net.transceiver.temperature_alarm', value=1)
    aggregator.assert_metric('system.net.transceiver.temperature_warning', value=1)
    lane_tags = ['device:eth0', 'lane:1', 'module_type:QSFP28']
    aggregator.assert_metric('system.net.transceiver.tx_bias_alarm', value=1, tags=lane_tags)
    aggregator.assert_metric('system.net.transceiver.tx_bias_warning', value=1, tags=lane_tags)
    # no voltage value, no voltage flag
    aggregator.assert_metric('system.net.transceiver.voltage_alarm', count=0)
    # no rx power thresholds, no rx power flag
    aggregator.assert_metric('system.net.transceiver.rx_power_alarm', count=0)


@mock.patch('datadog_checks.network.network.Platform.is_bsd', return_value=False)
@mock.patch('datadog_checks.network.network.Platform.is_linux', return_value=True)
def test_handle_transceiver_stats_skips_without_error(is_linux, is_bsd, aggregator, check, transceiver_data):
    # no module data, excluded interfaces and loopback must not submit or raise
    instance = {'collect_transceiver_metrics': True, 'excluded_interfaces': ['eth1']}
    check_instance = LinuxNetwork('network', {}, [instance])

    reader = transceiver.ModuleEEPROMReader(check_instance.log)
    with mock.patch('datadog_checks.network.check_linux.transceiver.get_transceiver_data', return_value=None):
        check_instance._handle_transceiver_stats('eth0', [], reader)
    check_instance._handle_transceiver_stats('eth1', [], reader)
    check_instance._handle_transceiver_stats('lo', [], reader)

    aggregator.assert_metric('system.net.transceiver.temperature', count=0)
    aggregator.assert_metric('system.net.transceiver.rx_power', count=0)
