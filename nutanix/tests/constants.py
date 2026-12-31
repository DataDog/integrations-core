# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

PCVM_NAME = "NTNX-10-0-0-165-PCVM-1767014640"
UBUNTU_VM_NAME = "ubuntu-vm"
RANDOM_VM_NAME = "random-vm"
OFF_VM_NAME = "test-vm-that-should-remain-off"
HOST_NAME = "10-0-0-103-aws-us-east-1a"

# extId values served by mock_http_get (see conftest.py).
CLUSTER_ID = "00064715-c043-5d8f-ee4b-176ec875554d"
SECOND_CLUSTER_ID = "aabbccdd-1111-2222-3333-444455556666"
HOST_ID = "d8787814-4fe8-4ba5-931f-e1ee31c294a6"
PCVM_ID = "63e222ec-87ff-491b-b7ba-9247752d44a3"
UBUNTU_VM_ID = "7b9d5b24-b99a-4c62-516c-0fe0c20411dd"
RANDOM_VM_ID = "a43c800e-256c-44b5-bdbc-14676bbe2942"
OFF_VM_ID = "2e59dd98-3bf9-4369-838f-3a589ee1d6df"

BASE_TAGS = ['nutanix', 'prism_central:10.0.0.197']

CLUSTER_TAGS = [
    'Team:agent-integrations',
    'cluster_category:cluster_value1',
    'cluster_category:cluster_value2',
    'cluster_category:cluster_value3',
    f'ntnx_cluster_id:{CLUSTER_ID}',
    'ntnx_cluster_name:datadog-nutanix-dev',
    'ntnx_operation_mode:normal',
    'nutanix',
    'prism_central:10.0.0.197',
]

HOST_TAGS = [
    'Team:agent-integrations',
    'cluster_category:cluster_value1',
    'cluster_category:cluster_value2',
    'cluster_category:cluster_value3',
    f'ntnx_cluster_id:{CLUSTER_ID}',
    'ntnx_cluster_name:datadog-nutanix-dev',
    'ntnx_connection_state:connected',
    f'ntnx_host_id:{HOST_ID}',
    'ntnx_host_name:10-0-0-103-aws-us-east-1a',
    'ntnx_host_type:hyper_converged',
    'ntnx_hypervisor_name:AHV 10.3',
    'ntnx_hypervisor_type:ahv',
    'ntnx_maintenance_state:normal',
    'ntnx_operation_mode:normal',
    'ntnx_type:host',
    'nutanix',
    'prism_central:10.0.0.197',
]

PCVM_TAGS = [
    f'ntnx_cluster_id:{CLUSTER_ID}',
    'ntnx_cluster_name:datadog-nutanix-dev',
    f'ntnx_host_id:{HOST_ID}',
    'ntnx_host_name:10-0-0-103-aws-us-east-1a',
    'ntnx_is_agent_vm:False',
    'ntnx_power_state:on',
    'ntnx_type:vm',
    f'ntnx_vm_id:{PCVM_ID}',
    'ntnx_vm_name:NTNX-10-0-0-165-PCVM-1767014640',
    'nutanix',
    'prism_central:10.0.0.197',
]

UBUNTU_VM_TAGS = [
    'Team:agent-integrations',
    f'ntnx_cluster_id:{CLUSTER_ID}',
    'ntnx_cluster_name:datadog-nutanix-dev',
    f'ntnx_host_id:{HOST_ID}',
    'ntnx_host_name:10-0-0-103-aws-us-east-1a',
    'ntnx_is_agent_vm:False',
    'ntnx_power_state:on',
    'ntnx_type:vm',
    f'ntnx_vm_id:{UBUNTU_VM_ID}',
    'ntnx_vm_name:ubuntu-vm',
    'nutanix',
    'prism_central:10.0.0.197',
    'vm_category:vm_value2',
]

RANDOM_VM_TAGS = [
    'Team:agent-integrations',
    'Team:platform-integrations',
    f'ntnx_cluster_id:{CLUSTER_ID}',
    'ntnx_cluster_name:datadog-nutanix-dev',
    f'ntnx_host_id:{HOST_ID}',
    'ntnx_host_name:10-0-0-103-aws-us-east-1a',
    'ntnx_is_agent_vm:False',
    'ntnx_power_state:on',
    'ntnx_type:vm',
    f'ntnx_vm_id:{RANDOM_VM_ID}',
    'ntnx_vm_name:random-vm',
    'nutanix',
    'prism_central:10.0.0.197',
    'vm_category:vm_value1',
]

OFF_VM_TAGS = [
    f'ntnx_cluster_id:{CLUSTER_ID}',
    'ntnx_cluster_name:datadog-nutanix-dev',
    f'ntnx_host_id:{HOST_ID}',
    'ntnx_host_name:10-0-0-103-aws-us-east-1a',
    'ntnx_is_agent_vm:False',
    'ntnx_power_state:off',
    'ntnx_type:vm',
    f'ntnx_vm_id:{OFF_VM_ID}',
    'ntnx_vm_name:test-vm-that-should-remain-off',
    'nutanix',
    'prism_central:10.0.0.197',
    'vm_category:vm_value3',
]

SECOND_CLUSTER_TAGS = [
    f'ntnx_cluster_id:{SECOND_CLUSTER_ID}',
    'ntnx_cluster_name:second-nutanix-cluster',
    'ntnx_operation_mode:normal',
    'nutanix',
    'prism_central:10.0.0.197',
]
