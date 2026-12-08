# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from datadog_checks.base import OpenMetricsBaseCheck, OpenMetricsBaseCheckV2


class OpenMetricsCheckV2(OpenMetricsBaseCheckV2):
    AGNOSTIC_HTTP_CLIENT = True

    def load_configuration_models(self, package_path: str | None = None) -> None:
        # The spec marks `metrics` as required (`metrics.required: true`), but the V2 scraper accepts
        # `extra_metrics` alone. V2 instances were never validated against this package's models: before
        # this subclass existed they ran as a bare `OpenMetricsBaseCheckV2`, whose package ships none.
        pass


class OpenMetricsCheck(OpenMetricsBaseCheck):
    AGNOSTIC_HTTP_CLIENT = True

    def __new__(cls, name, init_config, instances):
        instance = instances[0]

        if 'openmetrics_endpoint' in instance:
            return OpenMetricsCheckV2(name, init_config, instances)
        else:
            return super(OpenMetricsBaseCheck, cls).__new__(cls)
