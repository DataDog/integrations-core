# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os

from datadog_checks.dev import get_docker_hostname, get_here

HERE = get_here()
HOST = get_docker_hostname()
PORT = 8000


def get_fixture_path(filename):
    return os.path.join(HERE, 'fixtures', filename)


MOCKED_INSTANCE = {
    "openmetrics_endpoint": f"http://{HOST}:{PORT}/metrics",
    "tags": ['test:test'],
}

MOCKED_INSTANCE_RAY = {
    "openmetrics_endpoint": f"http://{HOST}:{PORT}/metrics_prefix",
    "tags": ['test:test'],
}

MOCKED_VERSION_ENDPOINT = f"http://{HOST}:{PORT}/version"
# The check derives the version URL by replacing `/metrics` in the OpenMetrics endpoint.
MOCKED_VERSION_ENDPOINT_RAY = f"http://{HOST}:{PORT}/version_prefix"

COMPOSE_FILE = os.path.join(HERE, 'docker', 'docker-compose.yaml')

METRICS_MOCK = [
    'avg.generation_throughput.toks_per_s',
    'avg.prompt.throughput.toks_per_s',
    'cache_config_info',
    'cpu_cache_usage_perc',
    'e2e_request_latency.seconds.bucket',
    'e2e_request_latency.seconds.count',
    'e2e_request_latency.seconds.sum',
    'generation_tokens.count',
    'gpu_cache_usage_perc',
    'inter_token_latency.seconds.bucket',
    'inter_token_latency.seconds.count',
    'inter_token_latency.seconds.sum',
    'kv_cache_usage_perc',
    'num_preemptions.count',
    'num_requests.running',
    'num_requests.swapped',
    'num_requests.waiting',
    'process.cpu_seconds.count',
    'process.max_fds',
    'process.open_fds',
    'process.resident_memory_bytes',
    'process.start_time_seconds',
    'process.virtual_memory_bytes',
    'prompt_tokens.count',
    'python.gc.collections.count',
    'python.gc.objects.collected.count',
    'python.gc.objects.uncollectable.count',
    'python.info',
    'request.generation_tokens.bucket',
    'request.generation_tokens.count',
    'request.generation_tokens.sum',
    'request.params.best_of.bucket',
    'request.params.best_of.count',
    'request.params.best_of.sum',
    'request.params.n.bucket',
    'request.params.n.count',
    'request.params.n.sum',
    'request.prompt_tokens.bucket',
    'request.prompt_tokens.count',
    'request.prompt_tokens.sum',
    'request.success.count',
    'request.time_per_output_token.seconds.bucket',
    'request.time_per_output_token.seconds.count',
    'request.time_per_output_token.seconds.sum',
    'time_per_output_token.seconds.bucket',
    'time_per_output_token.seconds.count',
    'time_per_output_token.seconds.sum',
    'time_to_first_token.seconds.bucket',
    'time_to_first_token.seconds.count',
    'time_to_first_token.seconds.sum',
]

GPU_METRICS_MOCK = [
    'admission_rejections.count',
    'engine_sleep_state',
    'estimated_flops_per_gpu.count',
    'estimated_read_bytes_per_gpu.count',
    'estimated_write_bytes_per_gpu.count',
    'external_prefix_cache.hits.count',
    'external_prefix_cache.queries.count',
    'iteration_tokens.bucket',
    'iteration_tokens.count',
    'iteration_tokens.sum',
    'mm_cache.hits.count',
    'mm_cache.queries.count',
    'nixl.bytes_transferred.bucket',
    'nixl.bytes_transferred.count',
    'nixl.bytes_transferred.sum',
    'nixl.num_descriptors.bucket',
    'nixl.num_descriptors.count',
    'nixl.num_descriptors.sum',
    'nixl.num_failed_notifications.count',
    'nixl.num_failed_transfers.count',
    'nixl.num_kv_expired_reqs.count',
    'nixl.num_notifications_after_expiry.count',
    'nixl.post_time.seconds.bucket',
    'nixl.post_time.seconds.count',
    'nixl.post_time.seconds.sum',
    'nixl.xfer_time.seconds.bucket',
    'nixl.xfer_time.seconds.count',
    'nixl.xfer_time.seconds.sum',
    'num_requests.waiting_by_reason',
    'prefix_cache.hits.count',
    'prefix_cache.queries.count',
    'prompt_tokens.by_source.count',
    'prompt_tokens.cached.count',
    'prompt_tokens.cached_by_source.count',
    'request.decode_time.seconds.bucket',
    'request.decode_time.seconds.count',
    'request.decode_time.seconds.sum',
    'request.inference_time.seconds.bucket',
    'request.inference_time.seconds.count',
    'request.inference_time.seconds.sum',
    'request.max_num_generation_tokens.bucket',
    'request.max_num_generation_tokens.count',
    'request.max_num_generation_tokens.sum',
    'request.num_preemptions.bucket',
    'request.num_preemptions.count',
    'request.num_preemptions.sum',
    'request.params.max_tokens.bucket',
    'request.params.max_tokens.count',
    'request.params.max_tokens.sum',
    'request.prefill_kv_computed_tokens.bucket',
    'request.prefill_kv_computed_tokens.count',
    'request.prefill_kv_computed_tokens.sum',
    'request.prefill_time.seconds.bucket',
    'request.prefill_time.seconds.count',
    'request.prefill_time.seconds.sum',
    'request.queue_time.seconds.bucket',
    'request.queue_time.seconds.count',
    'request.queue_time.seconds.sum',
    'request.render_duration.seconds.bucket',
    'request.render_duration.seconds.count',
    'request.render_duration.seconds.sum',
    'spec_decode.num_accepted_tokens.count',
    'spec_decode.num_accepted_tokens_per_pos.count',
    'spec_decode.num_draft_tokens.count',
]

METRICS_MOCK = [f'vllm.{m}' for m in METRICS_MOCK + GPU_METRICS_MOCK]
GPU_METRICS_MOCK = [f'vllm.{m}' for m in GPU_METRICS_MOCK]
