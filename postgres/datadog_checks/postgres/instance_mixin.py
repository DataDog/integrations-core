# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
from __future__ import annotations

from datadog_checks.base.utils.db.utils import resolve_db_host as agent_host_resolver
from datadog_checks.postgres.connection_pool import (
    AWSTokenProvider,
    AzureTokenProvider,
    PostgresConnectionArgs,
    TokenProvider,
)

from .config import build_config


class PostgresInstanceMixin:
    """
    How a PostgreSQL check instance identifies its database and connects to it: hostnames, the
    `database_instance` identifier and core tags, connection arguments, and managed auth token
    providers. Shared by `PostgreSql` and `PostgresTaskCheck`, which must identify and reach the
    database exactly like the instance it was derived from. Mixed into a `DatabaseCheck`.
    """

    def _init_instance(self) -> None:
        """Parse the instance configuration and set the tags derived from it."""
        self._resolved_hostname = None
        self._database_hostname = None
        self._cloud_metadata: dict[str, dict] | None = None

        config, validation_result = build_config(self)
        self._config = config
        self._validation_result = validation_result
        for error in validation_result.errors:
            self.log.error(error)
        for warning in validation_result.warnings:
            self.log.warning(warning)

        self.tag_manager.set_tags_from_list(self._config.tags, replace=True)
        self.add_core_tags()

    @property
    def reported_hostname(self):
        # type: () -> str
        if self._config.exclude_hostname:
            return None
        return self.resolved_hostname

    @property
    def resolved_hostname(self):
        # type: () -> str
        if self._resolved_hostname is None:
            if self._config.reported_hostname:
                self._resolved_hostname = self._config.reported_hostname
            else:
                self._resolved_hostname = self.resolve_db_host()
        return self._resolved_hostname

    @property
    def database_identifier_template(self) -> str:
        return self._config.database_identifier.template

    @property
    def database_identifier_params(self) -> dict:
        return {
            'resolved_hostname': self.resolved_hostname,
            'host': str(self._config.host),
            'port': str(self._config.port),
        }

    @property
    def cloud_metadata(self):
        if self._cloud_metadata is None:
            self._cloud_metadata = {
                "aws": self._config.aws.model_dump(),
                "azure": self._config.azure.model_dump(),
                "gcp": self._config.gcp.model_dump(),
            }
        return self._cloud_metadata

    @property
    def database_hostname(self):
        # type: () -> str
        if self._database_hostname is None:
            self._database_hostname = self.resolve_db_host()
        return self._database_hostname

    def add_core_tags(self):
        """
        Add tags that should be attached to every metric/event but which require check calculations outside the config.
        """
        self.tag_manager.set_tag("database_hostname", self.database_hostname, replace=True)
        self.tag_manager.set_tag("database_instance", self.database_identifier, replace=True)

    def resolve_db_host(self):
        return agent_host_resolver(self._config.host)

    def build_token_provider(self) -> TokenProvider | None:
        if self._config.aws.managed_authentication.enabled:
            return AWSTokenProvider(
                host=self._config.host,
                port=self._config.port,
                username=self._config.username,
                region=self._config.aws.region,
                role_arn=self._config.aws.managed_authentication.role_arn,
            )
        elif self._config.azure.managed_authentication.enabled:
            auth_type = self._config.azure.managed_authentication.auth_type
            return AzureTokenProvider(
                auth_type=auth_type,
                client_id=self._config.azure.managed_authentication.client_id,
                tenant_id=self._config.azure.managed_authentication.tenant_id,
                identity_scope=self._config.azure.managed_authentication.identity_scope,
            )
        else:
            return None

    def build_connection_args(self) -> PostgresConnectionArgs:
        if self._config.host == 'localhost' and self._config.password == '':
            return PostgresConnectionArgs(
                application_name=self._config.application_name,
                username=self._config.username,
            )
        else:
            return PostgresConnectionArgs(
                application_name=self._config.application_name,
                username=self._config.username,
                host=self._config.host,
                port=self._config.port,
                password=self._config.password,
                ssl_mode=self._config.ssl,
                ssl_cert=self._config.ssl_cert,
                ssl_root_cert=self._config.ssl_root_cert,
                ssl_key=self._config.ssl_key,
                ssl_password=self._config.ssl_password,
            )
