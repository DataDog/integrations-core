# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
# Generated from integrations-core watermarkpodautoscaler/assets/kubernetes/crds.yaml
# by generate_from_crds_yaml.py. Do not edit.

METRIC_MAP = {
    "controller_runtime_active_workers": "controller.active_workers",
    "controller_runtime_max_concurrent_reconciles": "controller.max_concurrent_reconciles",
    "controller_runtime_reconcile": "controller.reconcile",
    "controller_runtime_reconcile_errors": "controller.reconcile.errors",
    "controller_runtime_reconcile_time_seconds": "controller.reconcile.time",
    "leader_election_master_status": "leader_election.master_status",
    "workqueue_adds": "workqueue.adds",
    "workqueue_depth": "workqueue.depth",
    "workqueue_queue_duration_seconds": "workqueue.queue_duration",
    "workqueue_retries": "workqueue.retries",
    "workqueue_work_duration_seconds": "workqueue.work_duration",
    "wpa_controller_conditions": "conditions",
    "wpa_controller_converge_towards_watermark": "converge_towards_watermark",
    "wpa_controller_converge_towards_watermark_spec": "converge_towards_watermark_spec",
    "wpa_controller_dry_run": "dry_run",
    "wpa_controller_high_watermark": "high_watermark",
    "wpa_controller_lifecycle_control_status": "lifecycle_control_status",
    "wpa_controller_low_watermark": "low_watermark",
    "wpa_controller_max_replicas": "max_replicas",
    "wpa_controller_min_replicas": "min_replicas",
    "wpa_controller_replicas_scaling_effective": "replicas_scaling_effective",
    "wpa_controller_replicas_scaling_proposal": "replicas_scaling_proposal",
    "wpa_controller_restricted_scaling": "restricted_scaling",
    "wpa_controller_scaling_active": "scaling_active",
    "wpa_controller_transition_countdown": "transition_countdown",
    "wpa_controller_value": "value",
}
