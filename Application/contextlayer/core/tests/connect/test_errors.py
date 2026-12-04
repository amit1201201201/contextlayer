from app.connect.errors import (
    AuthFailed,
    ConnectorError,
    NotSupported,
    PermissionDenied,
    QuotaExceeded,
    RateLimited,
    SchemaUnavailable,
    Unreachable,
)


def test_all_subclass_connector_error():
    for cls in (Unreachable, AuthFailed, PermissionDenied, RateLimited,
                QuotaExceeded, SchemaUnavailable, NotSupported):
        assert issubclass(cls, ConnectorError)


def test_rate_limited_carries_retry_after():
    err = RateLimited(30.5)
    assert err.retry_after == 30.5
    assert "30.5" in str(err)


def test_not_supported_carries_capability():
    err = NotSupported("change_feed")
    assert err.capability == "change_feed"
    assert "change_feed" in str(err)
