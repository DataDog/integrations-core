# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

from datadog_checks.base.utils.db.utils import resolve_db_host as agent_host_resolver

from .config import MySQLConfig
from .connections import AWSTokenProvider, MySQLConnectionArgs


class MySQLInstanceMixin:
    """
    How a MySQL check instance identifies its database and connects to it: hostnames, the
    `database_instance` identifier and core tags, and connection arguments. Shared by the `mysql`
    check and the one-off task check, which must identify and reach the database exactly like the
    instance it was derived from. Mixed into a `DatabaseCheck`.
    """

    def _init_instance(self, init_config: dict) -> None:
        """Parse the instance configuration and set the tags derived from it."""
        self._resolved_hostname = None
        self._database_hostname = None
        self._config = MySQLConfig(self.instance, init_config)
        self.tag_manager.set_tags_from_list(self._config.tags, replace=True)  # Initialize from static config tags
        self.add_core_tags()
        self._cloud_metadata = self._config.cloud_metadata
        # Determine if using AWS managed authentication
        self._uses_aws_managed_auth = (
            'aws' in self.cloud_metadata
            and 'managed_authentication' in self.cloud_metadata.get('aws', {})
            and self.cloud_metadata['aws']['managed_authentication'].get('enabled', False)
        )
        self._token_provider = self._build_token_provider()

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
    def cloud_metadata(self):
        return self._cloud_metadata

    @property
    def database_identifier_template(self) -> str:
        return self._config.database_identifier.get('template') or '$resolved_hostname'

    @property
    def database_identifier_params(self) -> dict:
        return {
            'resolved_hostname': self.resolved_hostname,
            'host': str(self._config.host),
            'port': str(self._config.port),
            'mysql_sock': str(self._config.mysql_sock),
        }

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

    def _build_token_provider(self) -> AWSTokenProvider | None:
        if not self._uses_aws_managed_auth:
            return None
        aws_config = self.cloud_metadata['aws']
        aws_managed_authentication = aws_config['managed_authentication']
        return AWSTokenProvider(
            host=self._config.host,
            port=self._config.port,
            username=self._config.user,
            region=aws_config.get('region'),
            role_arn=aws_managed_authentication.get('role_arn'),
        )

    def build_connection_args(self) -> MySQLConnectionArgs:
        return MySQLConnectionArgs(
            host=self._config.host,
            port=self._config.port,
            user=self._config.user,
            password=self._config.password,
            unix_socket=self._config.mysql_sock,
            defaults_file=self._config.defaults_file,
            ssl=dict(self._config.ssl) if self._config.ssl else None,
            connect_timeout=self._config.connect_timeout,
            read_timeout=self._config.read_timeout,
            charset=self._config.charset,
            token_provider=self._token_provider,
        )
