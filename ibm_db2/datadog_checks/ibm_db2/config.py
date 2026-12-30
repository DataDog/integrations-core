# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from datadog_checks.base import is_affirmative
from datadog_checks.base.utils.containers import iter_unique

from .config_models import InstanceConfig, defaults, dict_defaults

CONFIG_MODELS_PACKAGE = 'datadog_checks.ibm_db2.config_models'

if TYPE_CHECKING:
    from .ibm_db2 import IbmDb2Check


def build_config(check: IbmDb2Check) -> InstanceConfig:
    """
    Build the typed instance configuration, folding `global_custom_queries` from `init_config` into
    `custom_queries` according to `use_global_custom_queries`.

    Raises `ConfigurationError` if the instance fails model validation.
    """
    instance = check.instance
    init_config = check.init_config
    args = dict(instance)
    args['service'] = instance.get('service') or init_config.get('service') or ''
    query_metrics = instance.get('query_metrics')
    if query_metrics is None:
        query_metrics = {}
    if isinstance(query_metrics, Mapping):
        args['query_metrics'] = {
            'enabled': True,
            'collection_interval': 10,
            'query_timeout': 10,
            **query_metrics,
        }

    query_activity = instance.get('query_activity')
    if query_activity is None:
        query_activity = {}
    if isinstance(query_activity, Mapping):
        args['query_activity'] = {
            'enabled': False,
            'collection_interval': 10,
            **{key: value for key, value in query_activity.items() if value is not None},
        }

    execution_plans = instance.get('execution_plans')
    if execution_plans is None:
        execution_plans = {}
    if isinstance(execution_plans, Mapping):
        args['execution_plans'] = {
            'enabled': False,
            **{key: value for key, value in execution_plans.items() if value is not None},
        }

    index_metrics = instance.get('index_metrics')
    if index_metrics is None:
        index_metrics = {}
    if isinstance(index_metrics, Mapping):
        args['index_metrics'] = {
            'enabled': True,
            'collection_interval': 300,
            'limit': 1000,
            **{key: value for key, value in index_metrics.items() if value is not None},
        }

    table_metrics = instance.get('table_metrics')
    if table_metrics is None:
        table_metrics = {}
    if isinstance(table_metrics, Mapping):
        args['table_metrics'] = {
            'enabled': False,
            'collection_interval': 300,
            'limit': 300,
            **{key: value for key, value in table_metrics.items() if value is not None},
        }

    custom_queries = list(instance.get('custom_queries', []))
    use_global_custom_queries = instance.get('use_global_custom_queries', True)
    if use_global_custom_queries == 'extend':
        custom_queries.extend(init_config.get('global_custom_queries', []))
    elif 'global_custom_queries' in init_config and is_affirmative(use_global_custom_queries):
        custom_queries = list(init_config.get('global_custom_queries', []))
    args['custom_queries'] = list(iter_unique(custom_queries))

    # The model defaults `connection_timeout` to 10, but an unset timeout has always meant "use the driver
    # default", so mark it as configured to keep the model from filling it in.
    args.setdefault('connection_timeout', None)

    collect_schemas = instance.get('collect_schemas')
    if collect_schemas is None:
        collect_schemas = {}
    if isinstance(collect_schemas, Mapping):
        args['collect_schemas'] = {
            **dict_defaults.instance_collect_schemas().model_dump(),
            **{key: value for key, value in collect_schemas.items() if value is not None},
        }

    config = check.load_configuration_model(
        CONFIG_MODELS_PACKAGE, 'InstanceConfig', args, check._get_config_model_context(args)
    )
    if config.execution_plans.enabled and not config.query_metrics.enabled:
        check.log.warning('Db2 execution plans require query metrics. Enable query_metrics.enabled to collect plans.')
    # The Agent ignores nonpositive intervals; background jobs need its effective cadence to stay alive.
    if config.min_collection_interval is None or config.min_collection_interval <= 0:
        config = config.model_copy(update={'min_collection_interval': defaults.instance_min_collection_interval()})
    return config
