# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import random
import time
from urllib.parse import quote, urljoin, urlparse  # noqa: F401

from datadog_checks.base import AgentCheck, OpenMetricsBaseCheckV2
from datadog_checks.base.checks.openmetrics.v2.scraper import OpenMetricsScraper
from datadog_checks.base.utils.http_exceptions import HTTPClientError

from .metrics import METRICS_MAP

DEFAULT_METADATA_ENDPOINT = '/v2'
DEFAULT_HEALTH_ENDPOINT = DEFAULT_METADATA_ENDPOINT + '/health/ready'
REPOSITORY_INDEX_ENDPOINT = DEFAULT_METADATA_ENDPOINT + '/repository/index'
MODEL_CONFIG_ENDPOINT = DEFAULT_METADATA_ENDPOINT + '/models/{}/config'

# Seconds to wait before calling the topology endpoints again after a failure, such as a restricted API.
MODEL_TOPOLOGY_RETRY_INTERVAL = 600
# Seconds after which a cached model config is fetched again, since Triton can reload a config without changing
# the model version.
MODEL_CONFIG_CACHE_TTL = 600

# Parameters of the TensorRT-LLM `tensorrt_llm_bls` model naming the models it calls, with their defaults.
BLS_MODEL_PARAMETERS = {
    'tensorrt_llm_model_name': 'tensorrt_llm',
    'tensorrt_llm_draft_model_name': None,
    'multimodal_encoders_name': None,
}
# Models the `tensorrt_llm_bls` model always calls, by hard-coded name.
BLS_FIXED_MODELS = ('preprocessing', 'postprocessing')


def get_internal_models(configs: dict[str, dict]) -> set[str]:
    """Return the names of the models that ensembles or TensorRT-LLM BLS models call."""
    internal = set()
    for config in configs.values():
        if config.get('platform') == 'ensemble':
            for step in config.get('ensemble_scheduling', {}).get('step', []):
                internal.add(step.get('model_name'))

        parameters = config.get('parameters', {})
        if 'tensorrt_llm_model_name' in parameters:
            internal.update(BLS_FIXED_MODELS)
            for key, default in BLS_MODEL_PARAMETERS.items():
                # Like the BLS model, ignore unset values and unfilled `${...}` template placeholders.
                value = parameters.get(key, {}).get('string_value', '')
                if name := default if value.startswith('${') or value == '' else value:
                    internal.add(name)
    return internal


class NvidiaTritonScraper(OpenMetricsScraper):
    def generate_sample_data(self, metric):
        for sample, tags, hostname in super().generate_sample_data(metric):
            if role := self.check.model_roles.get(sample.labels.get('model')):
                tags.append(f'triton_model_role:{role}')
            yield sample, tags, hostname


class NvidiaTritonCheck(OpenMetricsBaseCheckV2):
    # This will be the prefix of every metric and service check the integration sends
    DEFAULT_METRIC_LIMIT = 0
    __NAMESPACE__ = 'nvidia_triton'
    AGNOSTIC_HTTP_CLIENT = True

    def __init__(self, name, init_config, instances=None):
        super(NvidiaTritonCheck, self).__init__(name, init_config, instances)
        self.openmetrics_endpoint = self.instance["openmetrics_endpoint"]
        self.tags = self.instance.get('tags', [])
        self._metadata_endpoint = DEFAULT_METADATA_ENDPOINT
        self._health_endpoint = DEFAULT_HEALTH_ENDPOINT

        # Get the API server port if specified, otherwise use the default 8000.
        self.server_port = str(self.instance.get('server_port', 8000))

        self.collect_server_info = self.instance.get('collect_server_info', True)
        self.collect_model_topology = self.collect_server_info and self.instance.get('collect_model_topology', True)
        self.model_roles = {}
        self._model_configs = {}
        self._model_topology_retry_at = 0.0

        # Get the base url from the openmetrics endpoint and construct the server info API endpoint.
        if self.collect_server_info:
            parts = urlparse(self.openmetrics_endpoint)
            host = parts.hostname
            # urlparse strips the brackets from IPv6 literals; restore them before appending the port
            if ':' in host:
                host = f'[{host}]'
            # Delete the /metrics from the url and replace the openmetrics port by the server port
            self.server_info_api = parts._replace(path="", netloc=f'{host}:{self.server_port}').geturl()
        else:
            self.log.debug("Collecting server info through API is disabled.")
            return

    def create_scraper(self, config):
        return NvidiaTritonScraper(self, self.get_config_with_defaults(config))

    def get_default_config(self):
        return {
            "metrics": [METRICS_MAP],
            # Rename labels that are reserved in datadog.
            "rename_labels": {
                "version": "triton_model_version",
            },
        }

    @AgentCheck.metadata_entrypoint
    def _submit_version_metadata(self):
        endpoint = urljoin(self.server_info_api, self._metadata_endpoint)
        response = self.http.get(endpoint)

        if response.ok:
            data = response.json()
            version = data.get("version", "")
            version_split = version.split(".")
            if len(version_split) >= 3:
                major = version_split[0]
                minor = version_split[1]
                patch = version_split[2]

                version_raw = f'{major}.{minor}.{patch}'

                version_parts = {
                    'major': major,
                    'minor': minor,
                    'patch': patch,
                }
                self.set_metadata('version', version_raw, scheme='semver', part_map=version_parts)
            else:
                self.log.debug("Malformed Triton Server version format: %s", version)
        else:
            self.log.debug("Could not retrieve version metadata.")

    def _check_server_health(self):
        endpoint = urljoin(self.server_info_api, self._health_endpoint)
        response = self.http.get(endpoint)

        # Any 4xx or 5xx response from the API endpoint (/v2/health/ready) means the server is not ready
        if 400 <= response.status_code and response.status_code < 600:
            self.service_check('health.status', AgentCheck.CRITICAL, self.tags)
        if response.status_code == 200:
            self.service_check('health.status', AgentCheck.OK, self.tags)
        else:
            self.service_check('health.status', AgentCheck.UNKNOWN, self.tags)

    def _refresh_model_topology(self):
        if time.monotonic() < self._model_topology_retry_at:
            return

        try:
            response = self.http.post(urljoin(self.server_info_api, REPOSITORY_INDEX_ENDPOINT), json={'ready': True})
            response.raise_for_status()
            versions = {model['name']: model.get('version') for model in response.json()}

            # Only fetch the configs of new models, of models whose loaded version changed, and of expired entries.
            now = time.monotonic()
            model_configs = {}
            for name, version in versions.items():
                cached = self._model_configs.get(name)
                if cached is None or cached[0] != version or now >= cached[2]:
                    response = self.http.get(urljoin(self.server_info_api, MODEL_CONFIG_ENDPOINT.format(quote(name))))
                    response.raise_for_status()
                    # Spread the expiries so entries fetched together aren't all refetched in the same run.
                    cached = (version, response.json(), now + MODEL_CONFIG_CACHE_TTL * random.uniform(0.5, 1))
                model_configs[name] = cached
            internal = get_internal_models({name: config for name, (_, config, _) in model_configs.items()})
        except (HTTPClientError, ValueError, TypeError, KeyError, AttributeError) as e:
            # Keep the last known roles: a partial topology could tag an ensemble's steps as entry.
            self.log.debug(
                'Could not retrieve the model topology, retrying in %s seconds: %s', MODEL_TOPOLOGY_RETRY_INTERVAL, e
            )
            self._model_topology_retry_at = time.monotonic() + MODEL_TOPOLOGY_RETRY_INTERVAL
            return

        self._model_configs = model_configs
        self.model_roles = {name: 'internal' if name in internal else 'entry' for name in model_configs}

    def check(self, instance):
        # Refresh the topology first so this run's samples get the role tags.
        if self.collect_model_topology:
            self._refresh_model_topology()
        super().check(instance)
        if self.collect_server_info:
            self._submit_version_metadata()
            self._check_server_health()
