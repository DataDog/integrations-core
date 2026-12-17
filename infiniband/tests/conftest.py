# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os

import mock
import pytest

from datadog_checks.base.stubs import datadog_agent

from .common import (
    MOCK_DEVICE,
    MOCK_DEVICE_METADATA,
    MOCK_DEVICE_NETDEVS,
    MOCK_GID_ATTRS,
    MOCK_IB_COUNTER_DATA,
    MOCK_NETDEV_DEV_PORTS,
    MOCK_PHY_ETHTOOL_STATS,
    MOCK_PORT,
    MOCK_RATE_DATA,
    MOCK_RDMA_COUNTER_DATA,
    MOCK_STATUS_DATA,
)


@pytest.fixture(autouse=True)
def gpu_monitoring_enabled():
    # The check only runs when the Agent's GPU monitoring SKU is enabled; default it on for
    # tests that aren't specifically exercising that gating behavior. Patching the one key on
    # the stub's config dict leaves every other option answering normally.
    with mock.patch.dict(datadog_agent._config, {'gpu.enabled': True}):
        yield


@pytest.fixture
def instance():
    return {
        'tags': ['custom:tag'],
    }


def _is_valid_directory(path):
    # Mocks the directories name to return True so they exist
    return any(x in path for x in ['infiniband', 'ports', 'counters', 'hw_counters', 'gid_attrs', 'ndevs', 'types'])


def _get_directory_contents(path):
    # Set up the directory contents. Mock dict keys as file names
    if path.endswith('device/net'):
        return list(MOCK_DEVICE_NETDEVS)
    elif path.endswith('infiniband'):
        return [MOCK_DEVICE]
    elif 'ports' in path and not path.endswith(('counters', 'hw_counters')):
        return [MOCK_PORT]
    elif path.endswith('counters'):
        return list(MOCK_IB_COUNTER_DATA.keys())
    elif path.endswith('hw_counters'):
        return list(MOCK_RDMA_COUNTER_DATA.keys())
    return []


def _get_glob_matches(pattern):
    # Set up the file paths. Mock dict keys as file names
    base_dir = os.path.dirname(pattern)
    if 'counters/*' in pattern and 'hw_counters' not in pattern:
        return [os.path.join(base_dir, f) for f in MOCK_IB_COUNTER_DATA.keys()]
    elif 'hw_counters/*' in pattern:
        return [os.path.join(base_dir, f) for f in MOCK_RDMA_COUNTER_DATA.keys()]
    elif 'gid_attrs/ndevs/*' in pattern:
        return [os.path.join(base_dir, gid_index) for gid_index in MOCK_GID_ATTRS]
    return []


def _get_file_content(filename):
    # Set up mock file content. Mock dict keys to return dict values
    counter = os.path.basename(filename)
    parent = os.path.basename(os.path.dirname(filename))
    if filename.endswith('rate'):
        return MOCK_RATE_DATA
    elif counter in ('dev_port', 'dev_id') and parent in MOCK_NETDEV_DEV_PORTS:
        return MOCK_NETDEV_DEV_PORTS[parent]
    elif parent == 'ndevs' and counter in MOCK_GID_ATTRS:
        return MOCK_GID_ATTRS[counter]['netdev']
    elif parent == 'types' and counter in MOCK_GID_ATTRS:
        return MOCK_GID_ATTRS[counter]['type']
    if counter in MOCK_IB_COUNTER_DATA:
        return MOCK_IB_COUNTER_DATA[counter]
    elif counter in MOCK_RDMA_COUNTER_DATA:
        return MOCK_RDMA_COUNTER_DATA[counter]
    elif counter in MOCK_STATUS_DATA:
        return MOCK_STATUS_DATA[counter]
    elif counter in MOCK_DEVICE_METADATA:
        return MOCK_DEVICE_METADATA[counter]
    elif counter == 'link_layer':
        return 'InfiniBand'
    return '0'


@pytest.fixture
def mock_fs():
    # Set up the mock file system.
    # The mock_ib_dir function is used to mock the existence of the infiniband directory.
    # The mock_ib_sub_dir function is used to mock the existence of the subdirectories (device, ports, counters,
    # hw_counters).
    # The mock_counter_dir function is used to mock the contents of the subdirectories i.e. mock that the counter files
    # inside of counter and hw_counters exist.
    # The mock_glob function is used to mock the glob pattern function.
    # The mock_open function is used to mock the open function and return the mock file content.
    # The mock_ethtool function is used to mock the ethtool stats read through SIOCETHTOOL so that no real ioctl is
    # issued on the mock netdev.
    with (
        mock.patch('os.path.exists') as mock_ib_dir,
        mock.patch('os.path.isdir') as mock_ib_sub_dir,
        mock.patch('os.listdir') as mock_counter_dir,
        mock.patch('glob.glob') as mock_glob,
        mock.patch('builtins.open') as mock_open,
        mock.patch(
            'datadog_checks.infiniband.ethtool.get_ethtool_stats',
            return_value=dict(MOCK_PHY_ETHTOOL_STATS),
        ),
        mock.patch('datadog_checks.infiniband.check.query_port_max_capabilities', return_value=(None, None)),
    ):
        mock_ib_dir.return_value = True
        mock_ib_sub_dir.side_effect = _is_valid_directory
        mock_counter_dir.side_effect = _get_directory_contents
        mock_glob.side_effect = _get_glob_matches
        mock_open.side_effect = lambda f, *args, **kwargs: mock.mock_open(read_data=_get_file_content(f))()

        yield


@pytest.fixture
def caplog(caplog):
    # Needed for debug logs
    caplog.set_level("DEBUG")
    return caplog
