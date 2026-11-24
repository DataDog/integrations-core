# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import copy
import functools
import importlib
import logging
import os
import re
import threading
from collections import deque
from collections.abc import Iterable
from os.path import basename
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Deque,  # noqa: F401
)

import lazy_loader

from datadog_checks.base.agent import AGENT_RUNNING, aggregator, datadog_agent
from datadog_checks.base.config import is_affirmative
from datadog_checks.base.constants import ServiceCheck
from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.utils.agent.utils import should_profile_memory
from datadog_checks.base.utils.common import ensure_bytes, to_native_string
from datadog_checks.base.utils.fips import enable_fips
from datadog_checks.base.utils.format import json
from datadog_checks.base.utils.models import validation
from datadog_checks.base.utils.replay.constants import EnvVars
from datadog_checks.base.utils.tagging import GENERIC_TAGS
from datadog_checks.base.utils.tracing import traced_class

from ._config_ast import parse as _parse_ast_config

if AGENT_RUNNING:
    from datadog_checks.base.log import CheckLoggingAdapter, init_logging

else:
    from datadog_checks.base.stubs.log import CheckLoggingAdapter, init_logging

init_logging()

if datadog_agent.get_config('integration_tracing'):
    from ddtrace import patch

    # handle thread monitoring as an additional option
    # See: http://pypi.datadoghq.com/trace/docs/other_integrations.html#futures
    if datadog_agent.get_config('integration_tracing_futures'):
        patch(logging=True, requests=True, futures=True)
    else:
        patch(logging=True, requests=True)

if is_affirmative(datadog_agent.get_config('integration_profiling')):
    from ddtrace.profiling import Profiler

    prof = Profiler(service='datadog-agent-integrations')
    prof.start()

if TYPE_CHECKING:
    import inspect as _module_inspect
    import ssl  # noqa: F401
    import traceback as _module_traceback
    import unicodedata as _module_unicodedata

    from datadog_checks.base.utils.diagnose import Diagnosis
    from datadog_checks.base.utils.discovery import Service
    from datadog_checks.base.utils.http import RequestsWrapper
    from datadog_checks.base.utils.metadata import MetadataManager
    from datadog_checks.base.utils.remote_queries.contract import RemoteQueryEmit
    from datadog_checks.base.utils.remote_queries.handler import RemoteQueryHandler

inspect: _module_inspect = lazy_loader.load('inspect')
traceback: _module_traceback = lazy_loader.load('traceback')
unicodedata: _module_unicodedata = lazy_loader.load('unicodedata')

# Metric types for which it's only useful to submit once per set of tags
ONE_PER_CONTEXT_METRIC_TYPES = [aggregator.GAUGE, aggregator.RATE, aggregator.MONOTONIC_COUNT]
TYPO_SIMILARITY_THRESHOLD = 0.95


# Global list of secure fields that require trusted provider validation.
# This provides a fallback security check for integrations that haven't
# regenerated their models with require_trusted_provider in the spec.
GLOBAL_SECURE_FIELDS = frozenset(
    [
        'tls_cert',
        'tls_private_key',
        'tls_ca_cert',
        'kerberos_keytab',
        'kerberos_cache',
        'bearer_token_path',
        'auth_token',
        'private_key_path',
        'java_bin_path',
        'trust_store_path',
        'key_store_path',
        'tools_jar_path',
        # Legacy ssl_* aliases remapped to tls_* fields (via HTTP_CONFIG_REMAPPER or
        # read directly from the raw instance by kafka_consumer/kafka_actions). Gate
        # them like their tls_* equivalents so an alias cannot bypass the
        # trusted-provider check on the canonical field.
        'ssl_cert',
        'ssl_certfile',
        'ssl_key',
        'ssl_keyfile',
        'ssl_private_key',
        'ssl_ca_cert',
        'ssl_ca_certs',
        'ssl_cafile',
        'ssl_crlfile',
        # Legacy raw-instance path aliases read directly from the instance dict rather
        # than declared as spec/model fields, so only this raw-key fallback can gate
        # them. nagios reads nagios_perf_cfg/nagios_log and opens them for parsing and
        # tailing; http_check falls back to ca_certs for tls_ca_cert and passes it to
        # SSLContext.load_verify_locations.
        'nagios_perf_cfg',
        'nagios_log',
        'ca_certs',
        # Legacy HTTP_CONFIG_REMAPPER cert/key aliases remapped to tls_* fields. They are
        # raw instance keys rather than model fields, so only this fallback can gate them:
        # http_check reads client_cert/client_key, consul reads client_cert_file/
        # private_key_file/ca_bundle_file, and riak reads cacert, each loaded as a cert or
        # key file for the TLS connection.
        'client_cert',
        'client_key',
        'client_cert_file',
        'private_key_file',
        'ca_bundle_file',
        'cacert',
        # custom_queries (instance) and global_custom_queries (init_config) are read straight from the
        # raw config by QueryManager and executed as raw SQL. Gate them here so an untrusted provider
        # (e.g. Kubernetes pod annotations) cannot inject arbitrary queries; unlike the path fields
        # above they have no allowlist escape, so any list value from an untrusted provider is blocked.
        'custom_queries',
        'global_custom_queries',
    ]
)


@traced_class
class AgentCheck(object):
    """
    The base class for any Agent based integration.

    In general, you don't need to and you should not override anything from the base
    class except the `check` method but sometimes it might be useful for a Check to
    have its own constructor.

    When overriding `__init__` you have to remember that, depending on the configuration,
    the Agent might create several different Check instances and the method would be
    called as many times.

    Agent 6,7 signature:

        AgentCheck(name, init_config, instances)    # instances contain only 1 instance
        AgentCheck.check(instance)

    Agent 8 signature:

        AgentCheck(name, init_config, instance)     # one instance
        AgentCheck.check()                          # no more instance argument for check method

    !!! note
        when loading a Custom check, the Agent will inspect the module searching
        for a subclass of `AgentCheck`. If such a class exists but has been derived in
        turn, it'll be ignored - **you should never derive from an existing Check**.
    """

    # If defined, this will be the prefix of every metric/service check and the source type of events
    __NAMESPACE__ = ''

    OK, WARNING, CRITICAL, UNKNOWN = ServiceCheck

    # Used by `self.http` for an instance of RequestsWrapper
    HTTP_CONFIG_REMAPPER = None

    # Used by `create_tls_context` for an instance of RequestsWrapper
    TLS_CONFIG_REMAPPER = None

    # Used by `self.set_metadata` for an instance of MetadataManager
    #
    # This is a mapping of metadata names to functions. When you call `self.set_metadata(name, value, **options)`,
    # if `name` is in this mapping then the corresponding function will be called with the `value`, and the
    # return value(s) will be sent instead.
    #
    # Transformer functions must satisfy the following signature:
    #
    #    def transform_<NAME>(value: Any, options: dict) -> Union[str, Dict[str, str]]:
    #
    # If the return type is a string, then it will be sent as the value for `name`. If the return type is
    # a mapping type, then each key will be considered a `name` and will be sent with its (str) value.
    METADATA_TRANSFORMERS = None

    FIRST_CAP_RE = re.compile(rb'(.)([A-Z][a-z]+)')
    ALL_CAP_RE = re.compile(rb'([a-z0-9])([A-Z])')
    METRIC_REPLACEMENT = re.compile(rb'([^a-zA-Z0-9_.]+)|(^[^a-zA-Z]+)')
    TAG_REPLACEMENT = re.compile(rb'[,\+\*\-/()\[\]{}\s]')
    # Preserves hyphens (-) which are allowed in Datadog tags
    TAG_REPLACEMENT_PRESERVE_HYPHENS = re.compile(rb'[,\+\*/()\[\]{}\s]')
    MULTIPLE_UNDERSCORE_CLEANUP = re.compile(rb'__+')
    DOT_UNDERSCORE_CLEANUP = re.compile(rb'_*\._*')

    # allows to set a limit on the number of metric name and tags combination
    # this check can send per run. This is useful for checks that have an unbounded
    # number of tag values that depend on the input payload.
    # The logic counts one set of tags per gauge/rate/monotonic_count call, and de-duplicates
    # sets of tags for other metric types. The first N sets of tags in submission order will
    # be sent to the aggregator, the rest are dropped. The state is reset after each run.
    # See https://github.com/DataDog/integrations-core/pull/2093 for more information.
    DEFAULT_METRIC_LIMIT = 0

    # Checks that coordinate their unscheduling through the base cancellation lifecycle set
    # this to True. Their scheduled runs and remote-query bridge calls then share one
    # admission path, cancellation signaling, deferred one-time finalization, and the
    # `shutdown()` resource hook below. Opting in is deliberate: every other check keeps
    # exactly its current `run()`/`cancel()` behavior, including integrations that override
    # `cancel()` without calling `super()` (which opts out entirely).
    _lifecycle_managed = False

    # Allow tracing for classic integrations
    def __init_subclass__(cls, *args, **kwargs):
        try:
            # https://github.com/python/mypy/issues/4660
            super().__init_subclass__(*args, **kwargs)  # type: ignore
            return traced_class(cls)
        except Exception:
            return cls

    @classmethod
    def generate_configs(cls, service: Service) -> Iterable[dict[str, Any]]:
        """
        Yield candidate full configurations for service discovery.

        Integrations can opt into config discovery by declaring a discovery
        stanza in their spec and generating config_models.discovery.
        """
        from datadog_checks.base.utils.discovery.probe import generated_discovery_candidates

        return generated_discovery_candidates(cls, service)

    @classmethod
    def discover_config(cls, service_json: str) -> str:
        """
        Return discovered configurations for an AD service payload.

        The Agent calls this classmethod through rtloader. Candidate configs
        are generated by ``generate_configs`` and accepted only when the real
        check can run against their metric instances successfully. Returns the
        first accepted candidate only (first-match-wins); remaining candidates
        are not evaluated.
        """
        from datadog_checks.base.utils.discovery.probe import run_discovery

        return run_discovery(cls, service_json)

    def __init__(self, *args, **kwargs):
        # type: (*Any, **Any) -> None
        """
        Parameters:
            name (str):
                the name of the check
            init_config (dict):
                the `init_config` section of the configuration.
            instance (list[dict]):
                a one-element list containing the instance options from the
                configuration file (a list is used to keep backward compatibility with
                older versions of the Agent).
        """
        # NOTE: these variable assignments exist to ease type checking when eventually assigned as attributes.
        name = kwargs.get('name', '')
        init_config = kwargs.get('init_config', {})
        agentConfig = kwargs.get('agentConfig', {})
        instances = kwargs.get('instances', [])

        if len(args) > 0:
            name = args[0]
        if len(args) > 1:
            init_config = args[1]
        if len(args) > 2:
            # agent pass instances as tuple but in test we are usually using list, so we are testing for both
            if len(args) > 3 or not isinstance(args[2], (list, tuple)) or 'instances' in kwargs:
                # old-style init: the 3rd argument is `agentConfig`
                agentConfig = args[2]
                if len(args) > 3:
                    instances = args[3]
            else:
                # new-style init: the 3rd argument is `instances`
                instances = args[2]

        # NOTE: Agent 6+ should pass exactly one instance... But we are not abiding by that rule on our side
        # everywhere just yet. It's complicated... See: https://github.com/DataDog/integrations-core/pull/5573
        instance = instances[0] if instances else None

        self.provider = ''
        self.name = name  # type: str

        # Built before `check_id` is assigned below, because its setter forwards the value here.
        # Held separately from `self.log` because subclasses are free to replace that with a logger
        # of their own, as `PrometheusScraperMixin` does.
        logger = logging.getLogger('{}.{}'.format(__name__, self.name))
        self._log_adapter = CheckLoggingAdapter(logger)
        self.log = self._log_adapter

        self.check_id = ''
        self.init_config = init_config  # type: InitConfigType
        self.agentConfig = agentConfig  # type: AgentConfigType
        self.instance = instance  # type: InstanceType
        self.instances = instances  # type: List[InstanceType]
        self.warnings = []  # type: List[str]
        self.disable_generic_tags = (
            is_affirmative(self.instance.get('disable_generic_tags', False)) if instance else False
        )
        self.enable_legacy_tags_normalization = (
            is_affirmative(self.instance.get('enable_legacy_tags_normalization', True)) if instance else True
        )
        self.debug_metrics = {}
        if self.init_config is not None:
            self.debug_metrics.update(self.init_config.get('debug_metrics', {}))
        if self.instance is not None:
            self.debug_metrics.update(self.instance.get('debug_metrics', {}))

        # `self.hostname` is deprecated, use `datadog_agent.get_hostname()` instead
        self.hostname = datadog_agent.get_hostname()  # type: str

        metric_patterns = self.instance.get('metric_patterns', {}) if instance else {}
        if not isinstance(metric_patterns, dict):
            raise ConfigurationError('Setting `metric_patterns` must be a mapping')

        self.exclude_metrics_pattern = self._create_metrics_pattern(metric_patterns, 'exclude')
        self.include_metrics_pattern = self._create_metrics_pattern(metric_patterns, 'include')

        # TODO: Remove with Agent 5
        # Set proxy settings
        self.proxies = self._get_requests_proxy()
        if not self.init_config:
            self._use_agent_proxy = True
        else:
            self._use_agent_proxy = is_affirmative(self.init_config.get('use_agent_proxy', True))

        # TODO: Remove with Agent 5
        self.default_integration_http_timeout = float(self.agentConfig.get('default_integration_http_timeout', 9))

        self._deprecations = {
            'increment': (
                False,
                (
                    'DEPRECATION NOTICE: `AgentCheck.increment`/`AgentCheck.decrement` are deprecated, please '
                    'use `AgentCheck.gauge` or `AgentCheck.count` instead, with a different metric name'
                ),
            ),
            'device_name': (
                False,
                (
                    'DEPRECATION NOTICE: `device_name` is deprecated, please use a `device:` '
                    'tag in the `tags` list instead'
                ),
            ),
            'in_developer_mode': (
                False,
                'DEPRECATION NOTICE: `in_developer_mode` is deprecated, please stop using it.',
            ),
            'no_proxy': (
                False,
                (
                    'DEPRECATION NOTICE: The `no_proxy` config option has been renamed '
                    'to `skip_proxy` and will be removed in a future release.'
                ),
            ),
            'service_tag': (
                False,
                (
                    'DEPRECATION NOTICE: The `service` tag is deprecated and has been renamed to `%s`. '
                    'Set `disable_legacy_service_tag` to `true` to disable this warning. '
                    'The default will become `true` and cannot be changed in Agent version 8.'
                ),
            ),
            '_config_renamed': (
                False,
                (
                    'DEPRECATION NOTICE: The `%s` config option has been renamed '
                    'to `%s` and will be removed in a future release.'
                ),
            ),
        }  # type: Dict[str, Tuple[bool, str]]

        # Setup metric limits
        self.metric_limiter = self._get_metric_limiter(self.name, instance=self.instance)

        # Lazily load and validate config
        self._config_model_instance = None  # type: Any
        self._config_model_shared = None  # type: Any

        # Functions that will be called exactly once (if successful) before the first check run
        self.check_initializations = deque()  # type: Deque[Callable[[], None]]

        self.check_initializations.extend(
            [
                self.load_configuration_models,
                self.__initialize_persistent_cache_key_prefix,
            ]
        )

        # Unschedule-lifecycle state, shared between the scheduler thread (`run`) and the
        # Agent's cancellation thread (`cancel`). Only `_lifecycle_managed` checks engage
        # it: for every other check these fields stay untouched.
        self._lifecycle_lock = threading.Lock()
        self._cancelled = False
        self._finalized = False
        self._active_operations = 0

        self.__formatted_tags = None
        self.__logs_enabled = None
        self.__security_config = None
        self.__persistent_cache_key_prefix: str = ""

        if os.environ.get("GOFIPS", "0") == "1":
            enable_fips()

    def _create_metrics_pattern(self, metric_patterns, option_name):
        all_patterns = metric_patterns.get(option_name, [])

        if not isinstance(all_patterns, list):
            raise ConfigurationError('Setting `{}` of `metric_patterns` must be an array'.format(option_name))

        metrics_patterns = []
        for i, entry in enumerate(all_patterns, 1):
            if not isinstance(entry, str):
                raise ConfigurationError(
                    'Entry #{} of setting `{}` of `metric_patterns` must be a string'.format(i, option_name)
                )
            if not entry:
                self.log.debug(
                    'Entry #%s of setting `%s` of `metric_patterns` must not be empty, ignoring', i, option_name
                )
                continue

            metrics_patterns.append(entry)

        if metrics_patterns:
            return re.compile('|'.join(metrics_patterns))

        return None

    def _get_metric_limiter(self, name, instance=None):
        # type: (str, InstanceType) -> Optional[Limiter]
        limit = self._get_metric_limit(instance=instance)

        if limit > 0:
            # See Performance Optimizations in this package's README.md.
            from datadog_checks.base.utils.limiter import Limiter

            return Limiter(name, 'metrics', limit, self.warning)

        return None

    def _get_metric_limit(self, instance=None):
        # type: (InstanceType) -> int
        if instance is None:
            # NOTE: Agent 6+ will now always pass an instance when calling into a check, but we still need to
            # account for this case due to some tests not always passing an instance on init.
            self.log.debug(
                "No instance provided (this is deprecated!). Reverting to the default metric limit: %s",
                self.DEFAULT_METRIC_LIMIT,
            )
            return self.DEFAULT_METRIC_LIMIT

        max_returned_metrics = instance.get('max_returned_metrics', self.DEFAULT_METRIC_LIMIT)

        try:
            limit = int(max_returned_metrics)
        except (ValueError, TypeError):
            self.warning(
                "Configured 'max_returned_metrics' cannot be interpreted as an integer: %s. "
                "Reverting to the default limit: %s",
                max_returned_metrics,
                self.DEFAULT_METRIC_LIMIT,
            )
            return self.DEFAULT_METRIC_LIMIT

        # Do not allow to disable limiting if the class has set a non-zero default value.
        if limit == 0 and self.DEFAULT_METRIC_LIMIT > 0:
            self.warning(
                "Setting 'max_returned_metrics' to zero is not allowed. Reverting to the default metric limit: %s",
                self.DEFAULT_METRIC_LIMIT,
            )
            return self.DEFAULT_METRIC_LIMIT

        return limit

    @property
    def check_id(self) -> str:
        """
        The Agent's identifier for this check instance, in the form ``<name>:<instance hash>``.

        Empty until the Agent assigns it, which happens after construction and before the first run.
        """
        return self._check_id

    @check_id.setter
    def check_id(self, value: str) -> None:
        self._check_id = value
        # The adapter tags every log record with the id, so it needs the value as soon as we have it.
        self._log_adapter.set_check_id(value)

    @property
    def http(self) -> RequestsWrapper:
        """
        Provides logic to yield consistent network behavior based on user configuration.

        Only new checks or checks on Agent 6.13+ can and should use this for HTTP requests.
        """
        if not hasattr(self, '_http'):
            # See Performance Optimizations in this package's README.md.
            from datadog_checks.base.utils.http import RequestsWrapper

            self._http = RequestsWrapper(self.instance or {}, self.init_config, self.HTTP_CONFIG_REMAPPER, self.log)

        return self._http

    @property
    def logs_enabled(self):
        # type: () -> bool
        """
        Returns True if logs are enabled, False otherwise.
        """
        if self.__logs_enabled is None:
            self.__logs_enabled = bool(datadog_agent.get_config('logs_enabled'))

        return self.__logs_enabled

    @property
    def security_config(self) -> "validation.security.SecurityConfig":
        """
        Returns the integration security configuration, loaded once and cached.

        The security config controls file path validation for untrusted providers.
        """
        if self.__security_config is None:
            trusted_providers = datadog_agent.get_config('integration_trusted_providers')
            self.__security_config = validation.security.SecurityConfig(
                check_name=self.name,
                provider=self.provider,
                ignore_untrusted_file_params=bool(datadog_agent.get_config('integration_ignore_untrusted_file_params')),
                file_paths_allowlist=datadog_agent.get_config('integration_file_paths_allowlist') or [],
                trusted_providers=trusted_providers
                if trusted_providers is not None
                else list(validation.security.DEFAULT_TRUSTED_PROVIDERS),
                excluded_checks=datadog_agent.get_config('integration_security_excluded_checks') or [],
            )

        return self.__security_config

    @property
    def formatted_tags(self):
        # type: () -> str
        if self.__formatted_tags is None:
            normalized_tags = set()
            for tag in self.instance.get('tags', []):
                key, _, value = tag.partition(':')
                if not value:
                    continue

                if self.disable_generic_tags and key in GENERIC_TAGS:
                    key = '{}_{}'.format(self.name, key)

                normalized_tags.add('{}:{}'.format(key, value))

            self.__formatted_tags = ','.join(sorted(normalized_tags))

        return self.__formatted_tags

    @property
    def diagnosis(self) -> Diagnosis:
        """
        A Diagnosis object to register explicit diagnostics and record diagnoses.
        """
        if not hasattr(self, '_diagnosis'):
            # See Performance Optimizations in this package's README.md.
            from datadog_checks.base.utils.diagnose import Diagnosis

            self._diagnosis = Diagnosis(sanitize=self.sanitize)
        return self._diagnosis

    def get_tls_context(self, refresh=False, overrides=None):
        # type: (bool, Dict[AnyStr, Any]) -> ssl.SSLContext
        """
        Creates and cache an SSLContext instance based on user configuration.
        Note that user configuration can be overridden by using `overrides`.
        This should only be applied to older integration that manually set config values.

        Since: Agent 7.24
        """
        if not hasattr(self, '_tls_context_wrapper'):
            # See Performance Optimizations in this package's README.md.
            from datadog_checks.base.utils.tls import TlsContextWrapper

            self._tls_context_wrapper = TlsContextWrapper(
                self.instance or {}, self.TLS_CONFIG_REMAPPER, overrides=overrides
            )

        if refresh:
            self._tls_context_wrapper.refresh_tls_context()

        return self._tls_context_wrapper.tls_context

    @property
    def metadata_manager(self) -> MetadataManager:
        """
        Used for sending metadata via Go bindings.
        """
        if not hasattr(self, '_metadata_manager'):
            if not self.check_id and AGENT_RUNNING:
                raise RuntimeError('Attribute `check_id` must be set')

            # See Performance Optimizations in this package's README.md.
            from datadog_checks.base.utils.metadata import MetadataManager

            self._metadata_manager = MetadataManager(self.name, self.check_id, self.log, self.METADATA_TRANSFORMERS)

        return self._metadata_manager

    @property
    def check_version(self):
        # type: () -> str
        """
        Return the dynamically detected integration version.
        """
        if not hasattr(self, '_check_version'):
            # 'datadog_checks.<PACKAGE>.<MODULE>...'
            module_parts = self.__module__.split('.')
            package_path = '.'.join(module_parts[:2])
            package = importlib.import_module(package_path)

            # Provide a default just in case
            self._check_version = getattr(package, '__version__', '0.0.0')

        return self._check_version

    def _get_package_dir(self) -> Path:
        """Return the package directory of the concrete check subclass.

        Resolves the filesystem path of the top-level package for the check
        (e.g., ``datadog_checks/krakend/``). This is useful for locating
        data files shipped alongside the check code.

        The method follows the same ``__module__`` + ``importlib`` pattern
        used by :attr:`check_version`.
        """
        if not hasattr(self, '_package_dir'):
            module_parts = self.__module__.split('.')
            package_path = '.'.join(module_parts[:2])
            package = importlib.import_module(package_path)
            if package.__file__ is not None:
                self._package_dir = Path(package.__file__).parent
            elif hasattr(package, '__path__') and package.__path__:
                self._package_dir = Path(package.__path__[0])
            else:
                raise RuntimeError(
                    f"Cannot determine package directory for {package_path}: "
                    f"package has no __file__ or __path__ attribute"
                )
        return self._package_dir

    @property
    def in_developer_mode(self):
        # type: () -> bool
        self._log_deprecation('in_developer_mode')
        return False

    def persistent_cache_id(self) -> str:
        """
        Returns the ID that identifies this check instance in the Agent persistent cache.

        Overriding this method modifies the default behavior of the AgentCheck and can
        be used to customize when the persistent cache is invalidated. The default behavior
        defines the persistent cache ID as the digest of the full check configuration.

        Some per-check isolation is still applied to avoid different checks with the same ID to share the same keys.
        """
        return self.check_id.split(":")[-1]

    def log_typos_in_options(self, user_config, models_config, level):
        # See Performance Optimizations in this package's README.md.
        from jellyfish import jaro_winkler_similarity
        from pydantic import BaseModel

        user_configs = user_config or {}  # type: Dict[str, Any]
        models_config = models_config or {}
        typos = set()  # type: Set[str]

        known_options = {k for k, _ in models_config}  # type: Set[str]

        if isinstance(models_config, BaseModel):
            # Also add aliases, if any
            known_options.update(set(models_config.model_dump(by_alias=True)))

        unknown_options = [option for option in user_configs.keys() if option not in known_options]  # type: List[str]

        for unknown_option in unknown_options:
            similar_known_options = []  # type: List[Tuple[str, int]]
            for known_option in known_options:
                ratio = jaro_winkler_similarity(unknown_option, known_option)
                if ratio > TYPO_SIMILARITY_THRESHOLD:
                    similar_known_options.append((known_option, ratio))
                    typos.add(unknown_option)

            if len(similar_known_options) > 0:
                similar_known_options.sort(key=lambda option: option[1], reverse=True)
                similar_known_options_names = [option[0] for option in similar_known_options]  # type: List[str]
                message = (
                    'Detected potential typo in configuration option in {}/{} section: `{}`. Did you mean {}?'
                ).format(self.name, level, unknown_option, ', or '.join(similar_known_options_names))
                self.log.warning(message)
        return typos

    def load_configuration_models(self, package_path=None):
        if package_path is None:
            # 'datadog_checks.<PACKAGE>.<MODULE>...'
            module_parts = self.__module__.split('.')
            package_path = '{}.config_models'.format('.'.join(module_parts[:2]))
        if self._config_model_shared is None:
            shared_config = copy.deepcopy(self.init_config)
            context = self._get_config_model_context(shared_config)
            shared_model = self.load_configuration_model(package_path, 'SharedConfig', shared_config, context)
            try:
                self.log_typos_in_options(shared_config, shared_model, 'init_config')
            except Exception as e:
                self.log.debug("Failed to detect typos in `init_config` section: %s", e)
            if shared_model is not None:
                self._config_model_shared = shared_model

        if self._config_model_instance is None:
            instance_config = copy.deepcopy(self.instance)
            context = self._get_config_model_context(instance_config)
            instance_model = self.load_configuration_model(package_path, 'InstanceConfig', instance_config, context)
            try:
                self.log_typos_in_options(instance_config, instance_model, 'instances')
            except Exception as e:
                self.log.debug("Failed to detect typos in `instances` section: %s", e)
            if instance_model is not None:
                self._config_model_instance = instance_model

    @staticmethod
    def load_configuration_model(import_path, model_name, config, context):
        try:
            package = importlib.import_module(import_path)
        except ModuleNotFoundError as e:
            # Don't fail if there are no models
            if str(e).startswith('No module named '):
                return

            raise

        model = getattr(package, model_name, None)
        if model is not None:
            from pydantic import ValidationError

            try:
                config_model = model.model_validate(config, context=context)
            except ValidationError as e:
                errors = e.errors()
                num_errors = len(errors)
                message_lines = [
                    'Detected {} error{} while loading configuration model `{}`:'.format(
                        num_errors, 's' if num_errors > 1 else '', model_name
                    )
                ]

                for error in errors:
                    message_lines.append(
                        ' -> '.join(
                            # Start array indexes at one for user-friendliness
                            str(loc + 1) if isinstance(loc, int) else str(loc)
                            for loc in error['loc']
                        )
                    )
                    message_lines.append('  {}'.format(error['msg']))

                raise ConfigurationError('\n'.join(message_lines)) from None
            else:
                # Fallback security validation for fields in GLOBAL_SECURE_FIELDS.
                # This catches secure fields in integrations that haven't regenerated
                # their models with require_trusted_provider in the spec.
                try:
                    security_config = context.get('security_config')
                    configured_fields = context.get('configured_fields', frozenset())
                    for field_name in GLOBAL_SECURE_FIELDS & configured_fields:
                        value = config.get(field_name)
                        if value is not None:
                            validation.security.check_field_trusted_provider(field_name, value, security_config)
                except ValueError as e:
                    raise ConfigurationError(str(e)) from None
                return config_model

    def _get_config_model_context(self, config):
        return {
            'logger': self.log,
            'warning': self.warning,
            'configured_fields': frozenset(config),
            'security_config': self.security_config,
        }

    def register_secret(self, secret: str) -> None:
        """
        Register a secret to be scrubbed by `.sanitize()`.
        """
        if not hasattr(self, '_sanitizer'):
            # See Performance Optimizations in this package's README.md.
            from datadog_checks.base.utils.secrets import SecretsSanitizer

            # Configure lazily so that checks that don't use sanitization aren't affected.
            self._sanitizer = SecretsSanitizer()
            self.log.setup_sanitization(sanitize=self.sanitize)

        self._sanitizer.register(secret)

    def sanitize(self, text):
        # type: (str) -> str
        """
        Scrub any registered secrets in `text`.
        """
        try:
            sanitizer = self._sanitizer
        except AttributeError:
            return text
        else:
            return sanitizer.sanitize(text)

    def _context_uid(self, mtype, name, tags=None, hostname=None):
        # type: (int, str, Sequence[str], str) -> str
        return '{}-{}-{}-{}'.format(mtype, name, tags if tags is None else hash(frozenset(tags)), hostname)

    def multiple_histogram_buckets_unsupported_reason(self) -> str | None:
        """Return why `submit_histogram_bucket(..., multiple_buckets=True)` cannot be used, or `None` if it can.

        This probes the module-level aggregator rather than `_aggregator()`, because the discovery proxy
        implements every builtin and would hide what the running Agent supports.
        """
        # An isolated child only sees stand-ins for the aggregator, so it cannot tell whether the Agent supports
        # the multi-bucket builtin. Fail here instead of erroring mid-run in the parent after partial submission.
        if EnvVars.MESSAGE_INDICATOR in os.environ:
            return 'cannot be used with `process_isolation`'

        if not hasattr(aggregator, 'submit_histogram_bucket_multi'):
            return 'is not supported by this Agent version, upgrade the Agent to use it'

        return None

    def submit_histogram_bucket(
        self,
        name,
        value,
        lower_bound,
        upper_bound,
        monotonic,
        hostname,
        tags,
        raw=False,
        flush_first_value=False,
        *,
        multiple_buckets=False,
    ):
        # type: (str, float, int, int, bool, str, Sequence[str], bool, bool, bool) -> None
        """Submit one histogram bucket as part of a distribution.

        Set `multiple_buckets` when the bucket tags don't identify the bucket, for example when the bound tags are
        removed. The Agent then tracks each bucket by its bounds as well as its tags. This needs an Agent that
        provides `submit_histogram_bucket_multi` and doesn't work with `process_isolation`, so call
        `multiple_histogram_buckets_unsupported_reason()` first.
        """
        if value is None:
            # ignore metric sample
            return

        # make sure the value (bucket count) is an integer
        try:
            value = int(value)
        except ValueError:
            err_msg = 'Histogram: {} has non integer value: {}. Only integer are valid bucket values (count).'.format(
                repr(name), repr(value)
            )
            if not AGENT_RUNNING:
                raise ValueError(err_msg)
            self.warning(err_msg)
            return

        tags = self._normalize_tags_type(tags, metric_name=name)
        if hostname is None:
            hostname = ''

        current_aggregator = self._aggregator()
        submit_method = (
            current_aggregator.submit_histogram_bucket_multi
            if multiple_buckets
            else current_aggregator.submit_histogram_bucket
        )
        submit_method(
            self,
            self.check_id,
            self._format_namespace(name, raw),
            value,
            lower_bound,
            upper_bound,
            monotonic,
            hostname,
            tags,
            flush_first_value,
        )

    def database_monitoring_query_sample(self, raw_event):
        # type: (str) -> None
        if raw_event is None:
            return

        self._aggregator().submit_event_platform_event(self, self.check_id, to_native_string(raw_event), "dbm-samples")

    def database_monitoring_query_metrics(self, raw_event):
        # type: (str) -> None
        if raw_event is None:
            return

        self._aggregator().submit_event_platform_event(self, self.check_id, to_native_string(raw_event), "dbm-metrics")

    def database_monitoring_query_activity(self, raw_event):
        # type: (str) -> None
        if raw_event is None:
            return

        self._aggregator().submit_event_platform_event(self, self.check_id, to_native_string(raw_event), "dbm-activity")

    def database_monitoring_metadata(self, raw_event):
        # type: (str) -> None
        if raw_event is None:
            return

        self._aggregator().submit_event_platform_event(self, self.check_id, to_native_string(raw_event), "dbm-metadata")

    def event_platform_event(self, raw_event, event_track_type):
        # type: (str | bytes, str) -> None
        """Send an event platform event.

        Parameters:
            raw_event (str | bytes):
                JSON formatted string representing the event to send, or
                pre-encoded bytes for proto tracks such as ``genresources``
            event_track_type (str):
                type of event ingested and processed by the event platform
        """
        if raw_event is None:
            return
        if isinstance(raw_event, (bytearray, memoryview)):
            raw_event = bytes(raw_event)
        elif not isinstance(raw_event, bytes):
            raw_event = to_native_string(raw_event)
        self._aggregator().submit_event_platform_event(self, self.check_id, raw_event, event_track_type)

    def submit_generic_resource(self, *, type, key, fields, include, seen_at=None, expire_at=None):
        # type: (str, str, dict | None, dict, int | None, int | None) -> None
        """Ship a resource on the ``genresources`` event-platform track.

        ``fields`` is the resource body. ``include`` chooses what to keep from it:
        ``{"paths": [...], "map_paths": [...], "annotation_keys": [...]}``. Evaluated against ``fields``,
        ``paths`` select individual values, ``map_paths`` select whole flat maps (e.g.
        ``metadata.labels``), and ``annotation_keys`` glob ``metadata.annotations`` keys. A path that
        resolves to a structured object is dropped. Pass ``include=INCLUDE_ALL`` to ship ``fields``
        as-is — only safe when your code constructed every value, never for a raw upstream object.
        ``seen_at`` / ``expire_at`` are optional ``int`` unix-seconds.
        """
        if fields is None:
            return

        # stdlib json on purpose: module-level json is the orjson wrapper, which coerces datetime instead of failing.
        import json as _json

        # Lazy import: avoids loading the protobuf runtime for every check that imports base.py.
        from datadog_checks.base.utils.genresources import (
            GENRESOURCES_TRACK,
            INCLUDE_ALL,
            INTEGRATIONS_CORE_SOURCE,
            MAX_FIELDS_JSON_BYTES,
            GenericResource,
            GenericResourceEvent,
            apply_allow_list,
            find_invalid_include,
        )

        integration = self.name

        def _emit_dropped(count=1):
            datadog_agent.emit_agent_telemetry(integration, "datadog.agent.check.genresources.dropped", count, "count")

        if not key:
            self.log.warning("genresources: dropping resource with empty key for type=%s", type)
            _emit_dropped()
            return

        if not type:
            self.log.warning("genresources: dropping resource with empty type for key=%s", key)
            _emit_dropped()
            return

        if not isinstance(fields, dict):
            self.log.warning(
                "genresources: dropping resource with non-dict fields type=%s key=%s actual_type=%s",
                type,
                key,
                fields.__class__.__name__,
            )
            _emit_dropped()
            return

        if include is INCLUDE_ALL:
            # Caller built `fields` in code and owns its contents; ship as-is, no allow-list.
            included = fields
        else:
            if not isinstance(include, dict):
                self.log.warning(
                    "genresources: dropping resource with non-dict include type=%s key=%s actual_type=%s",
                    type,
                    key,
                    include.__class__.__name__,
                )
                _emit_dropped()
                return

            paths = include.get("paths", [])
            map_paths = include.get("map_paths", [])
            annotation_keys = include.get("annotation_keys", [])

            def _is_str_list(value):
                return isinstance(value, list) and all(isinstance(item, str) for item in value)

            if not (_is_str_list(paths) and _is_str_list(map_paths) and _is_str_list(annotation_keys)):
                self.log.warning("genresources: dropping resource with malformed include type=%s key=%s", type, key)
                _emit_dropped()
                return

            if any(not pattern.strip("*?") for pattern in annotation_keys):
                self.log.warning(
                    "genresources: dropping resource with catch-all annotation pattern type=%s key=%s", type, key
                )
                _emit_dropped()
                return

            invalid = find_invalid_include(fields, paths, map_paths)
            if invalid is not None:
                offending_path, reason = invalid
                self.log.warning(
                    "genresources: dropping resource (%s) path=%s type=%s key=%s", reason, offending_path, type, key
                )
                _emit_dropped()
                return

            included = apply_allow_list(fields, paths=paths, map_paths=map_paths, annotation_keys=annotation_keys)

        if not included:
            self.log.warning("genresources: dropping resource with empty inclusion type=%s key=%s", type, key)
            _emit_dropped()
            return

        try:
            fields_json = _json.dumps(included, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            self.log.exception("genresources: failed to encode fields for type=%s key=%s", type, key)
            _emit_dropped()
            return

        if len(fields_json) > MAX_FIELDS_JSON_BYTES:
            self.log.warning(
                "genresources: dropping oversize resource type=%s key=%s size=%d",
                type,
                key,
                len(fields_json),
            )
            _emit_dropped()
            return

        resource = GenericResource(type=type, key=key, fields_json=fields_json)

        def _set_seconds(ts, value, label):
            if value is None:
                return
            if isinstance(value, int) and not isinstance(value, bool):
                ts.seconds = value
            else:
                self.log.warning(
                    "genresources: ignoring non-int %s for type=%s key=%s value=%r", label, type, key, value
                )

        _set_seconds(resource.seen_at, seen_at, "seen_at")
        _set_seconds(resource.expire_at, expire_at, "expire_at")

        event = GenericResourceEvent(source=INTEGRATIONS_CORE_SOURCE, resource=resource)
        try:
            payload = event.SerializeToString()
        except Exception:
            self.log.exception("genresources: failed to serialize type=%s key=%s", type, key)
            _emit_dropped()
            return

        self.event_platform_event(payload, GENRESOURCES_TRACK)
        datadog_agent.emit_agent_telemetry(integration, "datadog.agent.check.genresources.emitted", 1, "count")

    def should_send_metric(self, metric_name):
        return not self._metric_excluded(metric_name) and self._metric_included(metric_name)

    def _metric_included(self, metric_name):
        if self.include_metrics_pattern is None:
            return True

        return self.include_metrics_pattern.search(metric_name) is not None

    def _metric_excluded(self, metric_name):
        if self.exclude_metrics_pattern is None:
            return False

        return self.exclude_metrics_pattern.search(metric_name) is not None

    def _aggregator(self) -> Any:
        """Return the active aggregator: proxy during a discovery probe, module singleton otherwise."""
        return getattr(self, '_discovery_aggregator', None) or aggregator

    def _submit_metric(
        self, mtype, name, value, tags=None, hostname=None, device_name=None, raw=False, flush_first_value=False
    ):
        # type: (int, str, float, Sequence[str], str, str, bool, bool) -> None
        if value is None:
            # ignore metric sample
            return

        name = self._format_namespace(name, raw)
        if not self.should_send_metric(name):
            return

        tags = self._normalize_tags_type(tags or [], device_name, name)
        if hostname is None:
            hostname = ''

        if self.metric_limiter:
            if mtype in ONE_PER_CONTEXT_METRIC_TYPES:
                # Fast path for gauges, rates, monotonic counters, assume one set of tags per call
                if self.metric_limiter.is_reached():
                    return
            else:
                # Other metric types have a legit use case for several calls per set of tags, track unique sets of tags
                context = self._context_uid(mtype, name, tags, hostname)
                if self.metric_limiter.is_reached(context):
                    return

        try:
            value = float(value)
        except ValueError:
            err_msg = 'Metric: {} has non float value: {}. Only float values can be submitted as metrics.'.format(
                repr(name), repr(value)
            )
            if not AGENT_RUNNING:
                raise ValueError(err_msg)
            self.warning(err_msg)
            return

        self._aggregator().submit_metric(self, self.check_id, mtype, name, value, tags, hostname, flush_first_value)

    def gauge(self, name, value, tags=None, hostname=None, device_name=None, raw=False):
        # type: (str, float, Sequence[str], str, str, bool) -> None
        """Sample a gauge metric.

        Parameters:
            name (str):
                the name of the metric
            value (float):
                the value for the metric
            tags (list[str]):
                a list of tags to associate with this metric
            hostname (str):
                a hostname to associate with this metric. Defaults to the current host.
            device_name (str):
                **deprecated** add a tag in the form `device:<device_name>` to the `tags` list instead.
            raw (bool):
                whether to ignore any defined namespace prefix
        """
        self._submit_metric(
            aggregator.GAUGE, name, value, tags=tags, hostname=hostname, device_name=device_name, raw=raw
        )

    def count(self, name, value, tags=None, hostname=None, device_name=None, raw=False):
        # type: (str, float, Sequence[str], str, str, bool) -> None
        """Sample a raw count metric.

        Parameters:
            name (str):
                the name of the metric
            value (float):
                the value for the metric
            tags (list[str]):
                a list of tags to associate with this metric
            hostname (str):
                a hostname to associate with this metric. Defaults to the current host.
            device_name (str):
                **deprecated** add a tag in the form `device:<device_name>` to the `tags` list instead.
            raw (bool):
                whether to ignore any defined namespace prefix
        """
        self._submit_metric(
            aggregator.COUNT, name, value, tags=tags, hostname=hostname, device_name=device_name, raw=raw
        )

    def monotonic_count(
        self, name, value, tags=None, hostname=None, device_name=None, raw=False, flush_first_value=False
    ):
        # type: (str, float, Sequence[str], str, str, bool, bool) -> None
        """Sample an increasing counter metric.

        Parameters:
            name (str):
                the name of the metric
            value (float):
                the value for the metric
            tags (list[str]):
                a list of tags to associate with this metric
            hostname (str):
                a hostname to associate with this metric. Defaults to the current host.
            device_name (str):
                **deprecated** add a tag in the form `device:<device_name>` to the `tags` list instead.
            raw (bool):
                whether to ignore any defined namespace prefix
            flush_first_value (bool):
                whether to sample the first value
        """
        self._submit_metric(
            aggregator.MONOTONIC_COUNT,
            name,
            value,
            tags=tags,
            hostname=hostname,
            device_name=device_name,
            raw=raw,
            flush_first_value=flush_first_value,
        )

    def rate(self, name, value, tags=None, hostname=None, device_name=None, raw=False):
        # type: (str, float, Sequence[str], str, str, bool) -> None
        """Sample a point, with the rate calculated at the end of the check.

        Parameters:
            name (str):
                the name of the metric
            value (float):
                the value for the metric
            tags (list[str]):
                a list of tags to associate with this metric
            hostname (str):
                a hostname to associate with this metric. Defaults to the current host.
            device_name (str):
                **deprecated** add a tag in the form `device:<device_name>` to the `tags` list instead.
            raw (bool):
                whether to ignore any defined namespace prefix
        """
        self._submit_metric(
            aggregator.RATE, name, value, tags=tags, hostname=hostname, device_name=device_name, raw=raw
        )

    def histogram(self, name, value, tags=None, hostname=None, device_name=None, raw=False):
        # type: (str, float, Sequence[str], str, str, bool) -> None
        """Sample a histogram metric.

        Parameters:
            name (str):
                the name of the metric
            value (float):
                the value for the metric
            tags (list[str]):
                a list of tags to associate with this metric
            hostname (str):
                a hostname to associate with this metric. Defaults to the current host.
            device_name (str):
                **deprecated** add a tag in the form `device:<device_name>` to the `tags` list instead.
            raw (bool):
                whether to ignore any defined namespace prefix
        """
        self._submit_metric(
            aggregator.HISTOGRAM, name, value, tags=tags, hostname=hostname, device_name=device_name, raw=raw
        )

    def historate(self, name, value, tags=None, hostname=None, device_name=None, raw=False):
        # type: (str, float, Sequence[str], str, str, bool) -> None
        """Sample a histogram based on rate metrics.

        Parameters:
            name (str):
                the name of the metric
            value (float):
                the value for the metric
            tags (list[str]):
                a list of tags to associate with this metric
            hostname (str):
                a hostname to associate with this metric. Defaults to the current host.
            device_name (str):
                **deprecated** add a tag in the form `device:<device_name>` to the `tags` list instead.
            raw (bool):
                whether to ignore any defined namespace prefix
        """
        self._submit_metric(
            aggregator.HISTORATE, name, value, tags=tags, hostname=hostname, device_name=device_name, raw=raw
        )

    def increment(self, name, value=1, tags=None, hostname=None, device_name=None, raw=False):
        # type: (str, float, Sequence[str], str, str, bool) -> None
        """Increment a counter metric.

        Parameters:
            name (str):
                the name of the metric
            value (float):
                the value for the metric
            tags (list[str]):
                a list of tags to associate with this metric
            hostname (str):
                a hostname to associate with this metric. Defaults to the current host.
            device_name (str):
                **deprecated** add a tag in the form `device:<device_name>` to the `tags` list instead.
            raw (bool):
                whether to ignore any defined namespace prefix
        """
        self._log_deprecation('increment')
        self._submit_metric(
            aggregator.COUNTER, name, value, tags=tags, hostname=hostname, device_name=device_name, raw=raw
        )

    def decrement(self, name, value=-1, tags=None, hostname=None, device_name=None, raw=False):
        # type: (str, float, Sequence[str], str, str, bool) -> None
        """Decrement a counter metric.

        Parameters:
            name (str):
                the name of the metric
            value (float):
                the value for the metric
            tags (list[str]):
                a list of tags to associate with this metric
            hostname (str):
                a hostname to associate with this metric. Defaults to the current host.
            device_name (str):
                **deprecated** add a tag in the form `device:<device_name>` to the `tags` list instead.
            raw (bool):
                whether to ignore any defined namespace prefix
        """
        self._log_deprecation('increment')
        self._submit_metric(
            aggregator.COUNTER, name, value, tags=tags, hostname=hostname, device_name=device_name, raw=raw
        )

    def service_check(self, name, status, tags=None, hostname=None, message=None, raw=False):
        # type: (str, ServiceCheckStatus, Sequence[str], str, str, bool) -> None
        """Send the status of a service.

        !!! warning "Soft Deprecation"
            When building new checks avoid submitting service checks.
            **Checks that already submit service checks will continue to do so.**

        Parameters:
            name (str):
                the name of the service check
            status (int):
                a constant describing the service status
            tags (list[str]):
                a list of tags to associate with this service check
            message (str):
                additional information or a description of why this status occurred.
            raw (bool):
                whether to ignore any defined namespace prefix
        """
        tags = self._normalize_tags_type(tags or [])
        if hostname is None:
            hostname = ''
        if message is None:
            message = ''
        else:
            message = to_native_string(message)

        message = self.sanitize(message)

        self._aggregator().submit_service_check(
            self, self.check_id, self._format_namespace(name, raw), status, tags, hostname, message
        )

    def send_log(self, data, cursor=None, stream='default'):
        # type: (dict[str, str], dict[str, Any] | None, str) -> None
        """Send a log for submission.

        Parameters:
            data (dict[str, str]):
                The log data to send. The following keys are treated specially, if present:

                - timestamp: should be an integer or float representing the number of seconds since the Unix epoch
                - ddtags: if not defined, it will automatically be set based on the instance's `tags` option
            cursor (dict[str, Any] or None):
                Metadata associated with the log which will be saved to disk. The most recent value may be
                retrieved with the `get_log_cursor` method.
            stream (str):
                The stream associated with this log, used for accurate cursor persistence.
                Has no effect if `cursor` argument is `None`.
        """
        attributes = data.copy()
        if 'ddtags' not in attributes and self.formatted_tags:
            attributes['ddtags'] = self.formatted_tags

        timestamp = attributes.get('timestamp')
        if timestamp is not None:
            # convert seconds to milliseconds
            attributes['timestamp'] = int(timestamp * 1000)

        datadog_agent.send_log(json.encode(attributes), self.check_id)

        if cursor is not None:
            self.write_persistent_cache(f'log_cursor_{stream}', json.encode(cursor))

    def get_log_cursor(self, stream='default'):
        # type: (str) -> dict[str, Any] | None
        """Returns the most recent log cursor from disk."""
        data = self.read_persistent_cache(f'log_cursor_{stream}')

        return json.decode(data) if data else None

    def _log_deprecation(self, deprecation_key, *args):
        # type: (str, *str) -> None
        """
        Logs a deprecation notice at most once per AgentCheck instance, for the pre-defined `deprecation_key`
        """
        sent, message = self._deprecations[deprecation_key]
        if sent:
            return

        self.warning(message, *args)
        self._deprecations[deprecation_key] = (True, message)

    # TODO: Remove once our checks stop calling it
    def service_metadata(self, meta_name, value):
        # type: (str, Any) -> None
        pass

    def set_metadata(self, name, value, **options):
        # type: (str, Any, **Any) -> None
        """Updates the cached metadata `name` with `value`, which is then sent by the Agent at regular intervals.

        Parameters:
            name (str):
                the name of the metadata
            value (Any):
                the value for the metadata. if ``name`` has no transformer defined then the
                raw ``value`` will be submitted and therefore it must be a ``str``
            options (Any):
                keyword arguments to pass to any defined transformer
        """
        self.metadata_manager.submit(name, value, options)

    @staticmethod
    def is_metadata_collection_enabled():
        # type: () -> bool
        return is_affirmative(datadog_agent.get_config('enable_metadata_collection'))

    @classmethod
    def metadata_entrypoint(cls, method):
        # type: (Callable[..., None]) -> Callable[..., None]
        """
        Skip execution of the decorated method if metadata collection is disabled on the Agent.

        Usage:

        ```python
        class MyCheck(AgentCheck):
            @AgentCheck.metadata_entrypoint
            def collect_metadata(self):
                ...
        ```
        """

        @functools.wraps(method)
        def entrypoint(self, *args, **kwargs):
            # type: (AgentCheck, *Any, **Any) -> None
            if not self.is_metadata_collection_enabled():
                return

            # NOTE: error handling still at the discretion of the wrapped method.
            method(self, *args, **kwargs)

        return entrypoint

    def __initialize_persistent_cache_key_prefix(self):
        if self.__persistent_cache_key_prefix:
            return

        namespace = ':'.join(self.check_id.split(':')[:-1])
        self.__persistent_cache_key_prefix = f'{namespace}:{self.persistent_cache_id()}_'

    def read_persistent_cache(self, key):
        # type: (str) -> str
        """Returns the value previously stored with `write_persistent_cache` for the same `key`.

        Parameters:
            key (str):
                the key to retrieve
        """
        return datadog_agent.read_persistent_cache(f"{self.__persistent_cache_key_prefix}{key}")

    def write_persistent_cache(self, key: str, value: str):
        # type: (str, str) -> None
        """Stores `value` in a persistent cache for this check instance.
        The cache is located in a path where the agent is guaranteed to have read & write permissions. Namely in
            - `%ProgramData%\\Datadog\\run` on Windows.
            - `/opt/datadog-agent/run` everywhere else.
        The cache is persistent between agent restarts but will be rebuilt if the check instance configuration changes.

        Parameters:
            key (str):
                the key to retrieve
            value (str):
                the value to store
        """
        datadog_agent.write_persistent_cache(f"{self.__persistent_cache_key_prefix}{key}", value)

    def set_external_tags(self, external_tags):
        # type: (Sequence[ExternalTagType]) -> None
        # Example of external_tags format
        # [
        #     ('hostname', {'src_name': ['test:t1']}),
        #     ('hostname2', {'src2_name': ['test2:t3']})
        # ]
        try:
            new_tags = []
            for hostname, source_map in external_tags:
                new_tags.append((to_native_string(hostname), source_map))
                for src_name, tags in source_map.items():
                    source_map[src_name] = self._normalize_tags_type(tags)
            datadog_agent.set_external_tags(new_tags)
        except IndexError:
            self.log.exception('Unexpected external tags format: %s', external_tags)
            raise

    def convert_to_underscore_separated(self, name):
        # type: (Union[str, bytes]) -> bytes
        """
        Convert from CamelCase to camel_case
        And substitute illegal metric characters
        """
        name = ensure_bytes(name)
        metric_name = self.FIRST_CAP_RE.sub(rb'\1_\2', name)
        metric_name = self.ALL_CAP_RE.sub(rb'\1_\2', metric_name).lower()
        metric_name = self.METRIC_REPLACEMENT.sub(rb'_', metric_name)
        return self.DOT_UNDERSCORE_CLEANUP.sub(rb'.', metric_name).strip(b'_')

    def warning(self, warning_message, *args, **kwargs):
        # type: (str, *Any, **Any) -> None
        """Log a warning message, display it in the Agent's status page and in-app.

        Using *args is intended to make warning work like log.warn/debug/info/etc
        and make it compliant with flake8 logging format linter.

        Parameters:
            warning_message (str):
                the warning message
            args (Any):
                format string args used to format the warning message e.g. `warning_message % args`
            kwargs (Any):
                not used for now, but added to match Python logger's `warning` method signature
        """
        warning_message = to_native_string(warning_message)
        # Interpolate message only if args is not empty. Same behavior as python logger:
        # https://github.com/python/cpython/blob/1dbe5373851acb85ba91f0be7b83c69563acd68d/Lib/logging/__init__.py#L368-L369
        if args:
            warning_message = warning_message % args
        frame = inspect.currentframe().f_back  # type: ignore
        lineno = frame.f_lineno
        # only log the last part of the filename, not the full path
        filename = basename(frame.f_code.co_filename)

        self.log.warning(warning_message, extra={'_lineno': lineno, '_filename': filename, '_check_id': self.check_id})
        self.warnings.append(warning_message)

    def get_warnings(self):
        # type: () -> List[str]
        """
        Return the list of warnings messages to be displayed in the info page
        """
        warnings = self.warnings
        self.warnings = []
        return warnings

    def get_diagnoses(self):
        # type: () -> str
        """
        Return the list of diagnosis as a JSON encoded string.

        The agent calls this method to retrieve diagnostics from integrations. This method
        runs explicit diagnostics if available.
        """
        return json.encode([d._asdict() for d in (self.diagnosis.diagnoses + self.diagnosis.run_explicit())])

    def _clear_diagnosis(self) -> None:
        if hasattr(self, '_diagnosis'):
            self._diagnosis.clear()

    def _get_requests_proxy(self):
        # type: () -> ProxySettings
        # TODO: Remove with Agent 5
        no_proxy_settings = {'http': None, 'https': None, 'no': []}  # type: ProxySettings

        # First we read the proxy configuration from datadog.conf
        proxies = self.agentConfig.get('proxy', datadog_agent.get_config('proxy'))
        if proxies:
            proxies = proxies.copy()

        # requests compliant dict
        if proxies and 'no_proxy' in proxies:
            proxies['no'] = proxies.pop('no_proxy')

        return proxies if proxies else no_proxy_settings

    def _format_namespace(self, s, raw=False):
        # type: (str, bool) -> str
        if not raw and self.__NAMESPACE__:
            return '{}.{}'.format(self.__NAMESPACE__, to_native_string(s))

        return to_native_string(s)

    def normalize(self, metric, prefix=None, fix_case=False):
        # type: (Union[str, bytes], Union[str, bytes], bool) -> str
        """
        Turn a metric into a well-formed metric name prefix.b.c

        Parameters:
            metric: The metric name to normalize
            prefix: A prefix to to add to the normalized name, default None
            fix_case: A boolean, indicating whether to make sure that the metric name returned is in "snake_case"
        """
        if isinstance(metric, str):
            metric = unicodedata.normalize('NFKD', metric).encode('ascii', 'ignore')

        if fix_case:
            name = self.convert_to_underscore_separated(metric)
            if prefix is not None:
                prefix = self.convert_to_underscore_separated(prefix)
        else:
            name = self.METRIC_REPLACEMENT.sub(rb'_', metric)
            name = self.DOT_UNDERSCORE_CLEANUP.sub(rb'.', name).strip(b'_')

        name = self.MULTIPLE_UNDERSCORE_CLEANUP.sub(rb'_', name)

        if prefix is not None:
            name = ensure_bytes(prefix) + b"." + name

        return to_native_string(name)

    def normalize_tag(self, tag):
        # type: (Union[str, bytes]) -> str
        """Normalize tag values.

        When `enable_legacy_tags_normalization` is True (default), this normalizes
        characters like '-' which are actually allowed in Datadog tags. This legacy
        behavior is preserved for backward compatibility.

        When `enable_legacy_tags_normalization` is False, hyphens are preserved in
        tag values, making it consistent with Datadog's official tag rules.
        """
        if isinstance(tag, str):
            tag = tag.encode('utf-8', 'ignore')

        if self.enable_legacy_tags_normalization:
            tag = self.TAG_REPLACEMENT.sub(rb'_', tag)
        else:
            tag = self.TAG_REPLACEMENT_PRESERVE_HYPHENS.sub(rb'_', tag)

        tag = self.MULTIPLE_UNDERSCORE_CLEANUP.sub(rb'_', tag)
        tag = self.DOT_UNDERSCORE_CLEANUP.sub(rb'.', tag).strip(b'_')
        return to_native_string(tag)

    def get_remote_query_handler(self) -> RemoteQueryHandler | None:
        """The check's composed remote-query capability, or None when it has none.

        Integrations that support remote queries return one handler here, composed with
        the check; the hook may use a function-local import so ordinary monitoring
        startup never imports the optional remote-query runtime. A fresh, cheap handler
        per bridge call is expected: handlers hold the check they serve, never shared
        request state.
        """
        return None

    def run_remote_query(self, request_json: str | bytes | bytearray, emit: RemoteQueryEmit) -> None:
        """Agent bridge entry point for the optional remote-query capability.

        The dispatcher validates the request's operation against the closed Remote Query
        vocabulary, then acquires one optional handler through `get_remote_query_handler`
        and dispatches directly through it: handler presence alone gates the capability,
        because a handler implements the complete protocol — resolve and execute. Requests
        are decoded JSON objects; the handler validates its operation's schema before
        accessing database state. Only metadata events cross `emit`, never rows.

        The Agent pins this loaded check for the call and prevents calls after shutdown.
        This path is independent of scheduled `check()` runs: implementations must use
        concurrency-safe database resources, honor the run deadline and `is_cancelled`,
        and release resources when the event generator is closed (including emit failure).

        `_lifecycle_managed` checks additionally admit the whole bridge call — resolve and
        execute alike — through the base cancellation lifecycle: a call that arrives after
        `cancel` is refused at admission with a retryable `cancelled` error event instead
        of touching the handler, and a cancel that arrives mid-call defers the check's
        teardown until the call has unwound (generator closed, emit callback failed, or
        exception propagated — every exit path releases the admission).
        """
        # Keep the optional runtime out of ordinary monitoring check startup.
        from datadog_checks.base.utils.remote_queries.events import (
            emit_agent_rpc_events,
            emit_event,
            failed_event,
            parse_agent_rpc_request,
        )
        from datadog_checks.base.utils.remote_queries.handler import (
            REMOTE_QUERY_OPERATION_RESOLVE_TARGET,
            REMOTE_QUERY_OPERATIONS,
        )

        if self._lifecycle_managed and not self._admit_lifecycle_operation():
            # Refuse at the boundary, before the request is parsed or the check is touched:
            # the fixed retryable outcome lets the backend re-dispatch after a reschedule
            # instead of waiting on a stream that will never answer.
            emit_event(emit, failed_event('cancelled', 'Remote query run was cancelled.', retryable=True))
            return
        try:
            request, started_at, failure = parse_agent_rpc_request(request_json)
            if failure is not None:
                emit_event(emit, failure)
                return
            assert request is not None
            operation = request.get('operation')
            if not isinstance(operation, str) or operation not in REMOTE_QUERY_OPERATIONS:
                emit_event(emit, failed_event('invalid_request', 'Unknown remote query operation.'))
                return
            handler = self.get_remote_query_handler()
            if handler is None:
                emit_event(emit, failed_event('unsupported_operation', 'Check does not support remote queries.'))
                return
            events = (
                handler.resolve(request)
                if operation == REMOTE_QUERY_OPERATION_RESOLVE_TARGET
                else handler.execute(request, started_at)
            )
            emit_agent_rpc_events(emit, events)
        finally:
            if self._lifecycle_managed:
                # Runs on every exit path, including emit-callback failure (the generator is
                # closed first) and mid-stream exceptions, so teardown can never overtake an
                # in-flight call on a check being unscheduled.
                self._release_lifecycle_operation()

    def run_tunnel_remote_query(self, request_json: str | bytes | bytearray) -> str:
        """Serve one Agent Magic Tunnel remote-query request and return its final answer.

        The Agent's tunnel path calls a synchronous `remote_query(request_json) -> str` method on
        the loaded check. Integrations that support remote queries expose it as a one-line
        delegation to this method; it is deliberately not defined on every check, because the
        Agent treats the presence of `remote_query` as the capability gate.

        The request is the tunnel's `resolve` or `execute` wire, validated by
        `datadog_checks.base.utils.remote_queries.tunnel`, and the answer is the single final
        JSON outcome the Agent parses. Capability, cancellation admission, and the handler are
        the same as for `run_remote_query`: a `_lifecycle_managed` check refuses a call that
        arrives after `cancel` with a retryable `cancelled` answer and defers its teardown
        until the call has unwound.
        """
        from datadog_checks.base.utils.remote_queries.tunnel import failed_answer, run_tunnel_remote_query

        if self._lifecycle_managed and not self._admit_lifecycle_operation():
            return failed_answer('cancelled', 'Remote query run was cancelled.')
        try:
            return run_tunnel_remote_query(self.get_remote_query_handler(), request_json)
        finally:
            if self._lifecycle_managed:
                self._release_lifecycle_operation()

    def check(self, instance):
        # type: (InstanceType) -> None
        raise NotImplementedError

    def cancel(self):
        # type: () -> None
        """Signal that the check is being unscheduled; no destructive work happens here.

        The Agent may call this from another thread while a scheduled run or a remote-query
        bridge call is executing, so this method only marks the check cancelled and runs
        `_on_cancel` to signal in-flight work. Resource teardown is deferred to
        `_finalize`: it runs here when no operation is in flight, and in the last
        operation's unwind otherwise. Integrations release resources by overriding
        `shutdown`, not this method.

        This base implementation engages only for `_lifecycle_managed` checks; every other
        check keeps whatever cancellation behavior it (or its own `cancel` override)
        defines.
        """
        if not self._lifecycle_managed:
            return
        self.log.debug("Marking check as cancelled")
        with self._lifecycle_lock:
            self._cancelled = True
            needs_finalize = self._active_operations == 0
        # Deliberately outside the lock: interrupting in-flight work and teardown may
        # block (network interrupts, waiting for loops) and must never hold up another
        # admission.
        self._on_cancel()
        if needs_finalize:
            self.log.debug("cancel() finalizing immediately, no operation is in flight")
            self._finalize()
        else:
            self.log.debug("cancel() deferred finalize, an operation is still in flight")

    @property
    def is_cancelled(self) -> bool:
        """Whether `cancel` has been signaled for this check.

        Long-running work admitted before the cancel should poll this and stop promptly
        instead of running to its own deadline on a check the Agent is tearing down. Only
        `_lifecycle_managed` checks ever see this become True.
        """
        return self._cancelled

    def _on_cancel(self) -> None:
        """Hook run by `cancel` after the check is marked cancelled, outside `_lifecycle_lock`.

        Override to signal in-flight work that must stop promptly — background loops,
        in-flight remote statements — without releasing anything a running operation still
        depends on. Keep it bounded: the Agent waits on this call with a timeout. The
        default does nothing.
        """

    def _stop_background_work(self) -> None:
        """Hook run by `_finalize` before `shutdown`, outside `_lifecycle_lock`.

        Override to wait for and tear down work the check owns that runs outside its
        scheduled runs, so `shutdown` never releases resources under a live loop. The
        default does nothing.
        """

    def _finalize(self) -> None:
        """Tear the check down: stop its background work, release its resources, drop its state.

        Runs at most once, and never while an admitted operation is executing: `cancel` and
        the admission pair between them guarantee that. Each step's failures are contained
        so teardown always completes.
        """
        with self._lifecycle_lock:
            if self._finalized:
                return
            self._finalized = True
        self.log.debug("Finalizing check: stopping background work and releasing resources")
        try:
            self._stop_background_work()
        except Exception:
            self.log.exception("Error stopping background work during teardown; continuing")
        try:
            self.shutdown()
        except Exception:
            self.log.exception("Error in shutdown() during teardown; continuing")
        # Dropping these breaks the reference cycles that would otherwise keep the check,
        # and everything it holds, from being reclaimed once the Agent lets go of it.
        self.check_initializations.clear()
        if hasattr(self, '_diagnosis'):
            del self._diagnosis
        self.log.debug("Check cleanup complete")

    def shutdown(self) -> None:
        """Release the resources this check holds for its whole lifetime, such as
        connections, connection pools and clients.

        Called once by `_finalize` during teardown, after `_stop_background_work` has
        stopped the check's background work, and never while a scheduled run or remote
        call is executing. To unschedule a check, call `cancel` rather than this method.
        The default is a no-op.
        """

    def _admit_lifecycle_operation(self) -> bool:
        """Admit one operation (scheduled run or remote bridge call) under `_lifecycle_lock`.

        Returns False when the check has been cancelled: no new operation may start on a
        check the Agent is tearing down. The caller must pair every True with
        `_release_lifecycle_operation`, on every exit path including exceptions and
        emit-callback failure.
        """
        with self._lifecycle_lock:
            if self._cancelled:
                return False
            self._active_operations += 1
            return True

    def _release_lifecycle_operation(self) -> None:
        """Release one admitted operation, finalizing when the last one leaves after a cancel.

        The finalize runs outside the lock, only when this release brings the
        active-operation count to zero on a cancelled check, so teardown never executes
        while an operation still uses the check.
        """
        with self._lifecycle_lock:
            self._active_operations -= 1
            needs_finalize = self._cancelled and self._active_operations == 0
        if needs_finalize:
            self.log.debug("Cancel was signaled during the operation, finalizing now that it has unwound")
            self._finalize()

    def run(self):
        # type: () -> str
        """Run one scheduled interval of the check, returning its error report, if any.

        `_lifecycle_managed` checks are admitted through the base cancellation lifecycle:
        a run refused because the check was cancelled returns an empty error report
        without touching the check, and a cancel that arrives mid-run defers the check's
        teardown to this method's exit.
        """
        if not self._lifecycle_managed:
            return self._run_scheduled_check()
        if not self._admit_lifecycle_operation():
            self.log.debug("run() skipped, check already cancelled")
            return ''
        try:
            return self._run_scheduled_check()
        finally:
            self._release_lifecycle_operation()

    def _run_scheduled_check(self):
        # type: () -> str
        """The scheduled check cycle: initializations, one `check()` call, error reporting."""
        try:
            self._clear_diagnosis()
            # Ignore check initializations if running in a separate process
            if is_affirmative(self.instance.get('process_isolation', self.init_config.get('process_isolation', False))):
                from datadog_checks.base.utils.replay.execute import run_with_isolation

                # The isolated process reports its own errors, so return them as this run's result
                error_report = run_with_isolation(self, aggregator, datadog_agent)
                if error_report:
                    return error_report
            else:
                self.run_check_initializations()

                instance = copy.deepcopy(self.instances[0])

                if 'set_breakpoint' in self.init_config:
                    from datadog_checks.base.utils.agent.debug import enter_pdb

                    enter_pdb(self.check, line=self.init_config['set_breakpoint'], args=(instance,))
                elif self.should_profile_memory():
                    # The 'profile_memory' key in self.init_config could be `/tmp/datadog-agent-memory-profiler*`
                    # that is generated by Datadog Agent.
                    # If we use `--m-dir` for `agent check` command, a hidden flag, it should be same as a given value.
                    namespaces = [self.init_config.get('profile_memory')]
                    for id in self.check_id.split(":"):
                        namespaces.append(id)
                    self.profile_memory(func=self.check, namespaces=namespaces, args=(instance,))
                else:
                    self.check(instance)

                if self.metric_limiter:
                    try:
                        reached_limit = self.metric_limiter.reached_limit
                        observed_count = self.metric_limiter.count
                        limit = self.metric_limiter.limit
                        self._on_metric_limit_state(reached_limit, observed_count, limit)
                    except Exception:
                        self.log.debug('Error handling metric limit state', exc_info=True)

            error_report = ''
        except Exception as e:
            message = self.sanitize(str(e))
            tb = self.sanitize(traceback.format_exc())
            error_report = json.encode([{'message': message, 'traceback': tb}])
        finally:
            if self.metric_limiter:
                if is_affirmative(self.debug_metrics.get('metric_contexts', False)):
                    debug_metrics = self.metric_limiter.get_debug_metrics()

                    # Reset so we can actually submit the metrics
                    self.metric_limiter.reset()

                    tags = self.get_debug_metric_tags()
                    for metric_name, value in debug_metrics:
                        self.gauge(metric_name, value, tags=tags, raw=True)

                self.metric_limiter.reset()

        return error_report

    def _on_metric_limit_state(self, reached_limit: bool, observed_count: int, limit: int) -> None:
        """Called once per run for checks with an active metric limiter."""
        pass

    def run_check_initializations(self):
        while self.check_initializations:
            initialization = self.check_initializations.popleft()
            try:
                initialization()
            except Exception:
                self.check_initializations.appendleft(initialization)
                raise

    def event(self, event):
        # type: (Event) -> None
        """Send an event.

        An event is a dictionary with the following keys and data types:

        ```python
        {
            "timestamp": int,        # the epoch timestamp for the event
            "event_type": str,       # the event name
            "api_key": str,          # the api key for your account
            "msg_title": str,        # the title of the event
            "msg_text": str,         # the text body of the event
            "aggregation_key": str,  # a key to use for aggregating events
            "alert_type": str,       # (optional) one of ('error', 'warning', 'success', 'info'), defaults to 'info'
            "source_type_name": str, # (optional) the source type name
            "host": str,             # (optional) the name of the host
            "tags": list,            # (optional) a list of tags to associate with this event
            "priority": str,         # (optional) specifies the priority of the event ("normal" or "low")
        }
        ```

        Parameters:
            event (dict[str, Any]):
                the event to be sent
        """
        # Enforce types of some fields, considerably facilitates handling in go bindings downstream
        for key, value in event.items():
            if not isinstance(value, (str, bytes)):
                continue

            try:
                event[key] = to_native_string(value)  # type: ignore
                # ^ Mypy complains about dynamic key assignment -- arguably for good reason.
                # Ideally we should convert this to a dict literal so that submitted events only include known keys.
            except UnicodeError:
                self.log.warning('Encoding error with field `%s`, cannot submit event', key)
                return

        if event.get('tags'):
            event['tags'] = self._normalize_tags_type(event['tags'])
        if event.get('timestamp'):
            event['timestamp'] = int(event['timestamp'])
        if event.get('aggregation_key'):
            event['aggregation_key'] = to_native_string(event['aggregation_key'])

        if self.__NAMESPACE__:
            event.setdefault('source_type_name', self.__NAMESPACE__)

        self._aggregator().submit_event(self, self.check_id, event)

    def _normalize_tags_type(self, tags, device_name=None, metric_name=None):
        # type: (Sequence[Union[None, str, bytes]], str, str) -> List[str]
        """
        Normalize tags contents and type:
        - append `device_name` as `device:` tag
        - normalize tags type
        - doesn't mutate the passed list, returns a new list
        """
        normalized_tags = []

        if device_name:
            self._log_deprecation('device_name')
            try:
                normalized_tags.append('device:{}'.format(to_native_string(device_name)))
            except UnicodeError:
                self.log.warning(
                    'Encoding error with device name `%r` for metric `%r`, ignoring tag', device_name, metric_name
                )

        for tag in tags:
            if tag is None:
                continue
            try:
                tag = to_native_string(tag)
            except UnicodeError:
                self.log.warning('Encoding error with tag `%s` for metric `%s`, ignoring tag', tag, metric_name)
                continue
            if self.disable_generic_tags:
                normalized_tags.append(self.degeneralise_tag(tag))
            else:
                normalized_tags.append(tag)
        return normalized_tags

    def degeneralise_tag(self, tag):
        split_tag = tag.split(':', 1)
        if len(split_tag) > 1:
            tag_name, value = split_tag
        else:
            tag_name = tag
            value = None

        if tag_name in GENERIC_TAGS:
            new_name = '{}_{}'.format(self.name, tag_name)
            if value:
                return '{}:{}'.format(new_name, value)
            else:
                return new_name
        else:
            return tag

    def get_debug_metric_tags(self):
        tags = ['check_name:{}'.format(self.name), 'check_version:{}'.format(self.check_version)]
        tags.extend(self.instance.get('tags', []))
        return tags

    def get_memory_profile_tags(self):
        # type: () -> List[str]
        tags = self.get_debug_metric_tags()
        tags.extend(self.instance.get('__memory_profiling_tags', []))
        return tags

    def should_profile_memory(self):
        # type: () -> bool
        return 'profile_memory' in self.init_config or (
            datadog_agent.tracemalloc_enabled() and should_profile_memory(datadog_agent, self.name)
        )

    def profile_memory(self, func, namespaces=None, args=(), kwargs=None, extra_tags=None):
        # type: (Callable[..., Any], Optional[Sequence[str]], Sequence[Any], Optional[Dict[str, Any]], Optional[List[str]]) -> None  # noqa: E501
        from datadog_checks.base.utils.agent.memory import profile_memory

        if namespaces is None:
            namespaces = self.check_id.split(':', 1)

        tags = self.get_memory_profile_tags()
        if extra_tags is not None:
            tags.extend(extra_tags)

        metrics = profile_memory(func, self.init_config, namespaces=namespaces, args=args, kwargs=kwargs)

        for m in metrics:
            self.gauge(m.name, m.value, tags=tags, raw=True)

    @staticmethod
    def load_config(yaml_str: str) -> Any:
        """
        Convenience wrapper to ease programmatic use of this class from the C API.
        """
        import subprocess
        import sys

        # Force UTF-8 encoding for subprocess
        env = os.environ.copy()
        env['PYTHONIOENCODING'] = 'utf-8'

        process = subprocess.Popen(
            [sys.executable, '-c', 'import sys, yaml; print(yaml.safe_load(sys.stdin.read()))'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        # Explicitly encode as UTF-8 to match PYTHONIOENCODING
        stdout, stderr = process.communicate(yaml_str.encode('utf-8'))
        if process.returncode != 0:
            raise ValueError(f'Failed to load config: {stderr.decode("utf-8", errors="replace")}')

        return _parse_ast_config(stdout.strip().decode('utf-8'))

    # Issue is defined here: https://github.com/DataDog/agent-payload/blob/master/healthplatform/healthplatform.pb.go#L131
    # Types are copied here for convenience and should be relatively stable
    # // ID is the unique identifier for the issue
    # Id string `protobuf:"bytes,1,opt,name=id,proto3" json:"id,omitempty"`
    # // IssueName is the human-readable name for the issue
    # IssueName string `protobuf:"bytes,2,opt,name=issue_name,json=issueName,proto3" json:"issue_name,omitempty"`
    # // Title is the short title/headline of the issue
    # Title string `protobuf:"bytes,3,opt,name=title,proto3" json:"title,omitempty"`
    # // Description is the detailed description of the issue
    # Description string `protobuf:"bytes,4,opt,name=description,proto3" json:"description,omitempty"`
    # // Category indicates the category of the issue (e.g., permissions, connectivity, etc.)
    # Category string `protobuf:"bytes,5,opt,name=category,proto3" json:"category,omitempty"`
    # // Location indicates where the issue occurred (e.g., core agent, log agent, etc.)
    # Location string `protobuf:"bytes,6,opt,name=location,proto3" json:"location,omitempty"`
    # // Severity indicates the impact level of the issue
    # Severity IssueSeverity `protobuf:"varint,7,opt,name=severity,proto3,enum=datadog.healthplatform.IssueSeverity"
    #  json:"severity,omitempty"`
    # // Source is the sub-agent or product that reported the issue
    # // (e.g., "logs", "apm", "error-tracking", "network-monitoring")
    # Source string `protobuf:"bytes,9,opt,name=source,proto3" json:"source,omitempty"`
    # // Extra is optional complementary structured information
    # Extra *structpb.Struct `protobuf:"bytes,10,opt,name=extra,proto3" json:"extra,omitempty"`
    # // Remediation provides steps to fix the issue
    # Remediation *Remediation `protobuf:"bytes,11,opt,name=remediation,proto3" json:"remediation,omitempty"`
    # // Tags are additional labels for the issue
    # Tags []string `protobuf:"bytes,12,rep,name=tags,proto3" json:"tags,omitempty"`
    # // IssueType snake_case version of issue name
    # IssueType string `protobuf:"bytes,14,opt,name=issue_type,json=issueType,proto3" json:"issue_type,omitempty"`

    # Remediation should be a dict with the following keys:
    # - summary: str
    # - steps: list[step]
    # Step should be a dict with the following keys:
    # - order: int
    # - text: str

    IssueSeverity = {'UNSPECIFIED': 0, 'LOW': 1, 'MEDIUM': 2, 'HIGH': 3}

    def report_issue(
        self,
        id: str,
        issue_name: str,
        issue_type: str,
        title: str = None,
        description: str = None,
        category: str = None,
        severity: int = 0,
        extra: dict = None,
        remediation: dict = None,
        tags: list = None,
    ):
        # Issue ID, Name, and Type are required
        if not id:
            raise ValueError("Issue ID is required")
        if not issue_name:
            raise ValueError("Issue Name is required")
        if not issue_type:
            raise ValueError("Issue Type is required")
        issue = {
            'id': id,
            'issue_name': issue_name,
            'issue_type': issue_type,
            'title': title,
            'description': description,
            'category': category,
            'location': "integrations",
            'severity': severity,
            'source': self.name,
            'extra': extra,
            'remediation': remediation,
            'tags': tags,
        }
        datadog_agent.report_issue(self.name, json.encode(issue))

    def resolve_issue(self, issue_id):
        datadog_agent.resolve_issue(issue_id)
