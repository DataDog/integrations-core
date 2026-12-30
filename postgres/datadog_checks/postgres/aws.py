# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import boto3
from botocore.credentials import CredentialProvider, CredentialResolver, DeferredRefreshableCredentials
from botocore.session import get_session

ROLE_SESSION_NAME = "datadog-rds-iam-auth-session"


class _AssumeRoleCredentialProvider(CredentialProvider):
    """
    Credential provider that assumes `role_arn` and returns refreshable credentials.

    botocore calls `_refresh` again whenever the temporary credentials are about to expire,
    so a long-lived client keeps working without being re-created.
    """

    METHOD = "datadog-rds-iam-assume-role"

    def __init__(self, role_arn):
        super().__init__()
        self._role_arn = role_arn
        self._sts_client = None

    def load(self):
        return DeferredRefreshableCredentials(refresh_using=self._refresh, method=self.METHOD)

    def _refresh(self):
        if self._sts_client is None:
            self._sts_client = boto3.client("sts")
        credentials = self._sts_client.assume_role(RoleArn=self._role_arn, RoleSessionName=ROLE_SESSION_NAME)[
            "Credentials"
        ]
        return {
            "access_key": credentials["AccessKeyId"],
            "secret_key": credentials["SecretAccessKey"],
            "token": credentials["SessionToken"],
            "expiry_time": credentials["Expiration"].isoformat(),
        }


def create_rds_client(region, role_arn=None):
    """
    Create an RDS client that can be reused to generate IAM auth tokens.

    Creating a boto3 session and client is expensive and the memory it allocates
    (service models, endpoint rulesets, ...) is not fully reclaimed, so callers that
    generate tokens periodically should create the client once and reuse it.

    Without `role_arn`, the default credential chain is used; its credentials are
    refreshed by botocore when they expire. With `role_arn`, the role is assumed
    lazily on first use and assumed again by botocore whenever the temporary
    credentials are about to expire.

    Credentials that botocore cannot refresh (e.g. static environment variables or a
    shared credentials file) are resolved once, when the client is created. Callers
    should discard the client when token generation fails so it can be re-created.
    """
    if role_arn:
        # when role_arn is defined, assume the role to generate the token
        # this can be used for cross-account access
        botocore_session = get_session()
        botocore_session.register_component(
            "credential_provider", CredentialResolver(providers=[_AssumeRoleCredentialProvider(role_arn)])
        )
        session = boto3.Session(botocore_session=botocore_session, region_name=region)
    else:
        session = boto3.Session(region_name=region)
    return session.client("rds")


def generate_rds_iam_token(host, port, username, region, role_arn=None, client=None):
    if client is None:
        client = create_rds_client(region, role_arn=role_arn)
    return client.generate_db_auth_token(DBHostname=host, Port=port, DBUsername=username)
