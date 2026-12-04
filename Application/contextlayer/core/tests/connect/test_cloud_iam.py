import httpx
import pytest

from app.connect.cloud_iam import clear_cache, fetch_azure_token
from app.connect.errors import AuthFailed, NotSupported


@pytest.fixture(autouse=True)
def _clear_token_cache():
    clear_cache()
    yield
    clear_cache()


def test_unknown_cloud_raises_not_supported():
    with pytest.raises(NotSupported):
        fetch_azure_token({"cloud": "not-a-real-cloud", "tenant_id": "t",
                            "client_id": "c", "client_secret": "s"})


def test_missing_tenant_raises_auth_failed():
    with pytest.raises(AuthFailed):
        fetch_azure_token({"client_id": "c", "client_secret": "s"})


def test_tenant_id_rejects_path_injection():
    with pytest.raises(AuthFailed):
        fetch_azure_token({"tenant_id": "evil.example/x", "client_id": "c",
                            "client_secret": "s"})


def test_fetches_and_caches_token():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/oauth2/v2.0/token")
        return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    values = {"tenant_id": "my-tenant", "client_id": "cid", "client_secret": "secret"}

    token = fetch_azure_token(values, client=client)
    assert token == "tok-1"

    # Second call must hit the cache, not the network — swap in a transport that errors.
    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not re-fetch a cached token")

    cached_client = httpx.Client(transport=httpx.MockTransport(fail_handler))
    assert fetch_azure_token(values, client=cached_client) == "tok-1"


def test_entra_rejection_raises_auth_failed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_client",
                                          "error_description": "bad secret"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    values = {"tenant_id": "my-tenant", "client_id": "cid", "client_secret": "wrong"}
    with pytest.raises(AuthFailed, match="bad secret"):
        fetch_azure_token(values, client=client)


from unittest.mock import patch

from app.connect.postgres import PostgresConnector


def test_engine_uses_cloud_iam_token_for_cloud_iam_auth_method():
    connector = PostgresConnector()
    config = {
        "auth_method": "cloud_iam", "host": "x.postgres.database.azure.com",
        "database": "db", "username": "svc", "tenant_id": "t",
        "client_id": "c", "client_secret": "s",
    }
    with patch("app.connect.postgres.fetch_azure_token", return_value="tok") as mock_fetch:
        engine = connector._engine(config)
    mock_fetch.assert_called_once_with(config)
    assert engine.url.password == "tok"
