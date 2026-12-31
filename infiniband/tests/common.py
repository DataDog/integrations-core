# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
MOCK_IB_COUNTER_DATA = {
    'port_rcv_data': '1000',
    'port_xmit_data': '2000',
    'port_rcv_packets': '100',
    'port_xmit_packets': '200',
}

# Counters whose submitted value equals the raw sysfs value. port_rcv_data and
# port_xmit_data are deliberately excluded: sysfs stores those in 4-byte words while the
# check submits bytes, so they are asserted on their own in
# test_data_counters_are_scaled_to_bytes rather than against the raw values above.
MOCK_IB_UNSCALED_COUNTER_DATA = {
    'port_rcv_packets': '100',
    'port_xmit_packets': '200',
}

MOCK_RDMA_COUNTER_DATA = {
    'rx_atomic_requests': '50',
    'tx_pkts': '150',
    'rx_bytes': '3000',
}

MOCK_STATUS_DATA = {
    'state': '4: ACTIVE',
    'phys_state': '5: LinkUp',
}

MOCK_RATE_DATA = '100 Gb/sec (4X EDR)'
MOCK_DEVICE_METADATA = {
    'fw_ver': '16.35.4030',
    'hca_type': 'MT4129',
    'board_id': 'MT_0000000438',
    'node_type': '1: CA',
}
MOCK_GID_ATTRS = {
    '0': {
        'netdev': 'ens5f0',
        'type': 'RoCE v2',
    },
}

# ethtool stats of the netdev backing the mock port, as read through SIOCETHTOOL. Only the
# PHY health counters the check consumes are listed here.
MOCK_PHY_ETHTOOL_STATS = {
    'rx_bits_phy': 1_000_000,
    'rx_corrected_bits_phy': 100,
    'rx_pcs_symbol_err_phy': 5,
    'link_down_events_phy': 2,
}

# Netdevs the kernel associates with the mock RDMA device itself
# (/sys/class/infiniband/<device>/device/net).
MOCK_DEVICE_NETDEVS = ['ens5f0']

# dev_port of each mock netdev (/sys/class/net/<netdev>/dev_port), used to attribute
# the netdevs of a multi-port function to IB ports.
MOCK_NETDEV_DEV_PORTS = {'ens5f0': '0'}

MOCK_DEVICE = 'mlx5_0'
MOCK_PORT = '1'
