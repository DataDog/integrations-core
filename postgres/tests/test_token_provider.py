# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import datetime
import time
from unittest.mock import MagicMock, Mock, patch

import pytest

from datadog_checks.postgres.connection_pool import (
    AWSTokenProvider,
    AzureTokenProvider,
    LRUConnectionPoolManager,
    PostgresConnectionArgs,
    TokenProvider,
)


def test_get_token_first_call():
    """Test that get_token() calls _fetch_token() on first call."""
    provider = MockTokenProvider()
    provider._fetch_token = Mock(return_value=("test_token", time.time() + 3600))

    token = provider.get_token()

    assert token == "test_token"
    assert provider._fetch_token.call_count == 1
    assert provider._token == "test_token"


def test_get_token_cached_token_valid():
    """Test that get_token() returns cached token when still valid."""
    provider = MockTokenProvider()
    provider._token = "cached_token"
    provider._expires_at = time.time() + 3600  # Valid for 1 hour
    provider._fetch_token = Mock()

    token = provider.get_token()

    assert token == "cached_token"
    assert provider._fetch_token.call_count == 0


def test_get_token_cached_token_expired():
    """Test that get_token() fetches new token when cached token is expired."""
    provider = MockTokenProvider()
    provider._token = "old_token"
    provider._expires_at = time.time() - 1  # Expired
    provider._fetch_token = Mock(return_value=("new_token", time.time() + 3600))

    token = provider.get_token()

    assert token == "new_token"
    assert provider._fetch_token.call_count == 1
    assert provider._token == "new_token"


def test_get_token_skew_handling():
    """Test that get_token() respects skew_seconds for token refresh."""
    provider = MockTokenProvider(skew_seconds=60)
    provider._token = "cached_token"
    # Token expires in 30 seconds, but skew is 60 seconds, so should refresh
    provider._expires_at = time.time() + 30
    provider._fetch_token = Mock(return_value=("new_token", time.time() + 3600))

    token = provider.get_token()

    assert token == "new_token"
    assert provider._fetch_token.call_count == 1


def test_thread_safety():
    """Test that TokenProvider is thread-safe."""
    import threading

    provider = MockTokenProvider()
    provider._fetch_token = Mock(return_value=("test_token", time.time() + 3600))

    results = []

    def get_token():
        results.append(provider.get_token())

    # Start multiple threads
    threads = [threading.Thread(target=get_token) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # All threads should get the same token
    assert all(token == "test_token" for token in results)
    # _fetch_token should only be called
    assert provider._fetch_token.call_count == 1


def test_aws_token_provider_initialization():
    """Test AWSTokenProvider initialization."""
    provider = AWSTokenProvider(
        host="test-host",
        port=5432,
        username="testuser",
        region="us-east-1",
        role_arn="arn:aws:iam::123456789012:role/test-role",
    )

    assert provider.host == "test-host"
    assert provider.port == 5432
    assert provider.username == "testuser"
    assert provider.region == "us-east-1"
    assert provider.role_arn == "arn:aws:iam::123456789012:role/test-role"
    assert provider.TOKEN_TTL_SECONDS == 900


def test_aws_token_provider_initialization_without_role_arn():
    """Test AWSTokenProvider initialization without role_arn."""
    provider = AWSTokenProvider(host="test-host", port=5432, username="testuser", region="us-east-1")

    assert provider.role_arn is None


@patch('datadog_checks.postgres.connection_pool.time.time')
@patch('datadog_checks.postgres.aws.create_rds_client')
@patch('datadog_checks.postgres.aws.generate_rds_iam_token')
def test_aws_fetch_token_with_role_arn(mock_generate_token, mock_create_client, mock_time):
    """Test AWS token fetching with role_arn."""
    mock_time.return_value = 1000.0
    mock_generate_token.return_value = "aws_token_123"

    provider = AWSTokenProvider(
        host="test-host",
        port=5432,
        username="testuser",
        region="us-east-1",
        role_arn="arn:aws:iam::123456789012:role/test-role",
    )

    token, expires_at = provider._fetch_token()

    assert token == "aws_token_123"
    assert expires_at == 1900.0  # 1000.0 + 900 (TOKEN_TTL_SECONDS)
    mock_generate_token.assert_called_once_with(
        host="test-host",
        port=5432,
        username="testuser",
        region="us-east-1",
        role_arn="arn:aws:iam::123456789012:role/test-role",
        client=mock_create_client.return_value,
    )
    mock_create_client.assert_called_once_with("us-east-1", role_arn="arn:aws:iam::123456789012:role/test-role")


@patch('datadog_checks.postgres.connection_pool.time.time')
@patch('datadog_checks.postgres.aws.create_rds_client')
@patch('datadog_checks.postgres.aws.generate_rds_iam_token')
def test_aws_fetch_token_without_role_arn(mock_generate_token, mock_create_client, mock_time):
    """Test AWS token fetching without role_arn."""
    mock_time.return_value = 1000.0
    mock_generate_token.return_value = "aws_token_456"

    provider = AWSTokenProvider(host="test-host", port=5432, username="testuser", region="us-east-1")

    token, expires_at = provider._fetch_token()

    assert token == "aws_token_456"
    assert expires_at == 1900.0
    mock_generate_token.assert_called_once_with(
        host="test-host",
        port=5432,
        username="testuser",
        region="us-east-1",
        role_arn=None,
        client=mock_create_client.return_value,
    )
    mock_create_client.assert_called_once_with("us-east-1", role_arn=None)


@patch('datadog_checks.postgres.aws.boto3.Session')
def test_aws_token_provider_reuses_rds_client(mock_session_class):
    """The boto3 session and RDS client are created once and reused across token refreshes."""
    mock_client = mock_session_class.return_value.client.return_value
    mock_client.generate_db_auth_token.side_effect = ["token_1", "token_2", "token_3"]

    provider = AWSTokenProvider(host="test-host", port=5432, username="testuser", region="us-east-1")

    tokens = []
    for _ in range(3):
        # Force a refresh on every call
        provider._expires_at = 0.0
        tokens.append(provider.get_token())

    assert tokens == ["token_1", "token_2", "token_3"]
    mock_session_class.assert_called_once_with(region_name="us-east-1")
    mock_session_class.return_value.client.assert_called_once_with("rds")
    assert mock_client.generate_db_auth_token.call_count == 3
    mock_client.generate_db_auth_token.assert_called_with(DBHostname="test-host", Port=5432, DBUsername="testuser")


@patch('datadog_checks.postgres.aws.boto3.client')
def test_aws_token_provider_role_arn_refreshes_credentials(mock_boto3_client):
    """
    With role_arn, the cached RDS client uses refreshable assumed-role credentials:
    the role is assumed again when the credentials expire, without creating a new RDS client.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    mock_sts = mock_boto3_client.return_value
    mock_sts.assume_role.side_effect = [
        {
            "Credentials": {
                "AccessKeyId": "AKIDFIRST",
                "SecretAccessKey": "secret1",
                "SessionToken": "session1",
                # botocore refreshes credentials that expire within 15 minutes (advisory) and must
                # refresh those that expire within 10 minutes (mandatory). 5 minutes is inside the
                # mandatory window, so the next use refreshes them. Update this if botocore changes
                # its refresh windows.
                "Expiration": now + datetime.timedelta(minutes=5),
            }
        },
        {
            "Credentials": {
                "AccessKeyId": "AKIDSECOND",
                "SecretAccessKey": "secret2",
                "SessionToken": "session2",
                "Expiration": now + datetime.timedelta(hours=1),
            }
        },
    ]

    provider = AWSTokenProvider(
        host="test-host",
        port=5432,
        username="testuser",
        region="us-east-1",
        role_arn="arn:aws:iam::123456789012:role/test-role",
    )
    # The role is assumed lazily, not when the provider is built
    assert mock_sts.assume_role.call_count == 0

    tokens = []
    for _ in range(3):
        provider._expires_at = 0.0
        tokens.append(provider.get_token())
    rds_client = provider._rds_client

    assert "AKIDFIRST" in tokens[0]
    assert "AKIDSECOND" in tokens[1]
    assert "AKIDSECOND" in tokens[2]
    assert provider._rds_client is rds_client
    mock_boto3_client.assert_called_once_with("sts")
    assert mock_sts.assume_role.call_count == 2
    mock_sts.assume_role.assert_called_with(
        RoleArn="arn:aws:iam::123456789012:role/test-role", RoleSessionName="datadog-rds-iam-auth-session"
    )


def _assumed_role_credentials(access_key_id, expires_in):
    return {
        "Credentials": {
            "AccessKeyId": access_key_id,
            "SecretAccessKey": "secret",
            "SessionToken": "session",
            "Expiration": datetime.datetime.now(datetime.timezone.utc) + expires_in,
        }
    }


@patch('datadog_checks.postgres.aws.boto3.client')
def test_aws_token_provider_role_arn_retries_failed_assume_role(mock_boto3_client):
    """A failed assume_role is retried on the next token refresh."""
    mock_sts = mock_boto3_client.return_value
    mock_sts.assume_role.side_effect = [
        Exception("sts unavailable"),
        _assumed_role_credentials("AKIDRETRY", datetime.timedelta(hours=1)),
    ]

    provider = AWSTokenProvider(
        host="test-host",
        port=5432,
        username="testuser",
        region="us-east-1",
        role_arn="arn:aws:iam::123456789012:role/test-role",
    )

    with pytest.raises(Exception, match="sts unavailable"):
        provider.get_token()
    assert provider._rds_client is None

    token = provider.get_token()

    assert "AKIDRETRY" in token
    assert mock_sts.assume_role.call_count == 2


def test_aws_token_provider_recovers_when_credentials_appear(monkeypatch, tmp_path):
    """
    If no credentials are available when the client is created, the client is discarded
    so that a later refresh picks up credentials once they are available.
    """
    from botocore.exceptions import NoCredentialsError

    for var in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
        "AWS_ROLE_ARN",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")

    provider = AWSTokenProvider(host="test-host", port=5432, username="testuser", region="us-east-1")

    with pytest.raises(NoCredentialsError):
        provider.get_token()
    assert provider._rds_client is None

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDAPPEARED")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")

    token = provider.get_token()

    assert "AKIDAPPEARED" in token
    assert provider._rds_client is not None


@patch('datadog_checks.postgres.aws.boto3.Session')
def test_generate_rds_iam_token_without_client(mock_session_class):
    """generate_rds_iam_token still works standalone and creates its own client."""
    from datadog_checks.postgres.aws import generate_rds_iam_token

    mock_session_class.return_value.client.return_value.generate_db_auth_token.return_value = "standalone_token"

    token = generate_rds_iam_token(host="test-host", port=5432, username="testuser", region="us-east-1")

    assert token == "standalone_token"
    mock_session_class.assert_called_once_with(region_name="us-east-1")


def test_aws_token_provider_integration():
    """Test AWSTokenProvider integration with get_token()."""
    with patch('datadog_checks.postgres.aws.generate_rds_iam_token') as mock_generate:
        mock_generate.return_value = "integration_token"

        provider = AWSTokenProvider(host="test-host", port=5432, username="testuser", region="us-east-1")

        # First call should fetch token
        token1 = provider.get_token()
        assert token1 == "integration_token"
        assert mock_generate.call_count == 1

        # Second call should use cached token
        token2 = provider.get_token()
        assert token2 == "integration_token"
        assert mock_generate.call_count == 1


def test_azure_token_provider_initialization():
    """Test AzureTokenProvider initialization."""
    provider = AzureTokenProvider(
        auth_type="managed_identity", client_id="test-client-id", identity_scope="https://test.scope/.default"
    )

    assert provider.auth_type == "managed_identity"
    assert provider.client_id == "test-client-id"
    assert provider.identity_scope == "https://test.scope/.default"


def test_azure_token_provider_initialization_without_scope():
    """Test AzureTokenProvider initialization without identity_scope."""
    provider = AzureTokenProvider(auth_type="managed_identity", client_id="test-client-id")

    assert provider.identity_scope is None


@patch('datadog_checks.postgres.azure.ManagedIdentityCredential')
def test_azure_fetch_token_with_scope(mock_credential_class):
    """Test Azure token fetching with custom scope."""
    mock_token = Mock()
    mock_token.token = "azure_token_123"
    mock_token.expires_on = 1900.0

    mock_credential = Mock()
    mock_credential.get_token.return_value = mock_token
    mock_credential_class.return_value = mock_credential

    provider = AzureTokenProvider(
        auth_type="managed_identity", client_id="test-client-id", identity_scope="https://custom.scope/.default"
    )

    token, expires_at = provider._fetch_token()

    assert token == "azure_token_123"
    assert expires_at == 1900.0
    mock_credential_class.assert_called_once_with(client_id="test-client-id")
    mock_credential.get_token.assert_called_once_with("https://custom.scope/.default")


@patch('datadog_checks.postgres.azure.ManagedIdentityCredential')
def test_azure_fetch_token_without_scope(mock_credential_class):
    """Test Azure token fetching without custom scope (uses default)."""
    mock_token = Mock()
    mock_token.token = "azure_token_456"
    mock_token.expires_on = 2000.0

    mock_credential = Mock()
    mock_credential.get_token.return_value = mock_token
    mock_credential_class.return_value = mock_credential

    provider = AzureTokenProvider(auth_type="managed_identity", client_id="test-client-id")

    token, expires_at = provider._fetch_token()

    assert token == "azure_token_456"
    assert expires_at == 2000.0
    mock_credential_class.assert_called_once_with(client_id="test-client-id")
    mock_credential.get_token.assert_called_once_with("https://ossrdbms-aad.database.windows.net/.default")


def test_azure_token_provider_integration():
    """Test AzureTokenProvider integration with get_token()."""
    with patch('datadog_checks.postgres.azure.ManagedIdentityCredential') as mock_credential_class:
        mock_token = Mock()
        mock_token.token = "integration_azure_token"
        mock_token.expires_on = time.time() + 3600

        mock_credential = Mock()
        mock_credential.get_token.return_value = mock_token
        mock_credential_class.return_value = mock_credential

        provider = AzureTokenProvider(auth_type="managed_identity", client_id="test-client-id")

        # First call should fetch token
        token1 = provider.get_token()
        assert token1 == "integration_azure_token"
        assert mock_credential.get_token.call_count == 1

        # Second call should use cached token
        token2 = provider.get_token()
        assert token2 == "integration_azure_token"
        assert mock_credential.get_token.call_count == 1


def test_multiple_connection_pools_no_token_collision():
    """
    Test that multiple LRUConnectionPoolManager instances with different token providers
    don't have token collision issues.
    """
    # Create two different mock token providers that return different tokens
    token_provider_1 = MockTokenProvider()
    token_provider_1._fetch_token = Mock(return_value=("token_for_rds_1", time.time() + 3600))

    token_provider_2 = MockTokenProvider()
    token_provider_2._fetch_token = Mock(return_value=("token_for_rds_2", time.time() + 3600))

    # Create connection args for two different RDS instances
    conn_args_1 = PostgresConnectionArgs(
        application_name="test_rds_1",
        username="user1",
        host="rds-instance-1.amazonaws.com",
        port=5432,
    )

    conn_args_2 = PostgresConnectionArgs(
        application_name="test_rds_2",
        username="user2",
        host="rds-instance-2.amazonaws.com",
        port=5432,
    )

    # Create two connection pool managers with different token providers
    pool_manager_1 = LRUConnectionPoolManager(
        max_db=2,
        base_conn_args=conn_args_1,
        token_provider=token_provider_1,
    )

    pool_manager_2 = LRUConnectionPoolManager(
        max_db=2,
        base_conn_args=conn_args_2,
        token_provider=token_provider_2,
    )

    # Mock the ConnectionPool to capture what connection_class is passed
    # and simulate connections to verify the token provider behavior
    captured_pools = []

    def mock_ConnectionPool(*args, **pool_kwargs):
        # Capture the kwargs and connection_class
        connection_class = pool_kwargs.get('connection_class')
        conn_kwargs = pool_kwargs.get('kwargs', {})

        captured_pools.append(
            {
                'connection_class': connection_class,
                'kwargs': conn_kwargs.copy() if conn_kwargs else {},
            }
        )

        # Create a mock pool
        mock_pool = MagicMock()
        return mock_pool

    with patch('datadog_checks.postgres.connection_pool.ConnectionPool', side_effect=mock_ConnectionPool):
        # Create pools
        pool_manager_1._create_pool("db1")
        pool_manager_2._create_pool("db2")

    # Verify that pools were created
    assert len(captured_pools) == 2, "Should have created 2 connection pools"

    # Get the pools for each RDS instance
    pool_1 = captured_pools[0]
    pool_2 = captured_pools[1]

    # Simulate what happens when a connection is established by calling the connect method
    # This will trigger the token provider logic
    conn_class_1 = pool_1['connection_class']
    conn_class_2 = pool_2['connection_class']

    # Call connect to see what token each would use
    # We need to mock the parent connect to capture the password
    with patch('psycopg.Connection.connect') as mock_parent_connect:
        mock_parent_connect.return_value = MagicMock()

        # Call connect for pool 1 with its kwargs
        conn_class_1.connect(**pool_1['kwargs'])
        password_1 = mock_parent_connect.call_args[1].get('password')

        # Call connect for pool 2 with its kwargs
        conn_class_2.connect(**pool_2['kwargs'])
        password_2 = mock_parent_connect.call_args[1].get('password')

    # Verify no collision - each pool manager uses its own token provider
    assert password_1 == "token_for_rds_1"
    assert password_2 == "token_for_rds_2"

    # Verify each token provider was called independently
    assert token_provider_1._fetch_token.call_count >= 1, "Token provider 1 should be called at least once"
    assert token_provider_2._fetch_token.call_count >= 1, "Token provider 2 should be called at least once"

    # Clean up
    pool_manager_1.close_all()
    pool_manager_2.close_all()


@pytest.mark.parametrize(
    'client_id, tenant_id, expected_kwargs',
    [
        (None, None, {'client_id': None, 'tenant_id': None}),
        ('c', None, {'client_id': 'c', 'tenant_id': None}),
        (None, 't', {'client_id': None, 'tenant_id': 't'}),
        ('c', 't', {'client_id': 'c', 'tenant_id': 't'}),
    ],
)
@patch('datadog_checks.postgres.azure.WorkloadIdentityCredential')
def test_workload_identity_credential_kwargs(mock_cred, client_id, tenant_id, expected_kwargs):
    mock_token = Mock()
    mock_token.token = "wi_token"
    mock_token.expires_on = time.time() + 3600
    mock_cred.return_value.get_token.return_value = mock_token

    provider = AzureTokenProvider(auth_type='workload_identity', client_id=client_id, tenant_id=tenant_id)
    provider.get_token()

    mock_cred.assert_called_once_with(**expected_kwargs)


def test_azure_workload_identity_token_provider_integration():
    """Test AzureTokenProvider with workload_identity auth_type."""
    with patch('datadog_checks.postgres.azure.WorkloadIdentityCredential') as mock_credential_class:
        mock_token = Mock()
        mock_token.token = "integration_wi_token"
        mock_token.expires_on = time.time() + 3600

        mock_credential = Mock()
        mock_credential.get_token.return_value = mock_token
        mock_credential_class.return_value = mock_credential

        provider = AzureTokenProvider(auth_type='workload_identity', client_id="test-client", tenant_id="test-tenant")

        # First call should fetch token
        token1 = provider.get_token()
        assert token1 == "integration_wi_token"
        assert mock_credential.get_token.call_count == 1

        # Second call should use cached token
        token2 = provider.get_token()
        assert token2 == "integration_wi_token"
        assert mock_credential.get_token.call_count == 1


class MockTokenProvider(TokenProvider):
    """Mock implementation of TokenProvider for testing."""

    def _fetch_token(self):
        return "mock_token", time.time() + 3600
