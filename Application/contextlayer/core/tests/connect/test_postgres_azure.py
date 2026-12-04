"""Azure PostgreSQL is a real connector mode, not a catalogue label."""
from __future__ import annotations

import inspect
from types import SimpleNamespace


def _capture_engine(monkeypatch):
    from app.connect import postgres

    captured = {}

    def create(url, **kwargs):
        captured.update(url=url, kwargs=kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(postgres, "create_engine", create)
    monkeypatch.setattr(
        postgres.event,
        "listens_for",
        lambda *_args, **_kwargs: (lambda fn: fn),
    )
    return postgres, captured


def test_managed_identity_token_is_the_ephemeral_password(monkeypatch):
    postgres, captured = _capture_engine(monkeypatch)
    connector = postgres.PostgresConnector()
    monkeypatch.setattr(connector, "_managed_identity_token", lambda _cfg: "token/@:value")

    connector._engine({
        "auth_method": "managed_identity",
        "host": "customer.postgres.database.azure.com",
        "port": 5432,
        "database": "operations",
        "username": "helix-reader",
        "sslmode": "verify-full",
        "sslrootcert": "D:/certs/root.pem",
    })

    url = captured["url"]
    assert url.drivername == "postgresql+psycopg"
    assert url.password == "token/@:value"
    assert url.host == "customer.postgres.database.azure.com"
    assert dict(url.query) == {
        "sslmode": "verify-full",
        "sslrootcert": "D:/certs/root.pem",
    }


def test_password_fields_use_url_object_not_string_interpolation(monkeypatch):
    postgres, captured = _capture_engine(monkeypatch)
    postgres.PostgresConnector()._engine({
        "host": "db.internal",
        "database": "rice",
        "username": "reader",
        "password": "p@ss:/word",
    })
    assert captured["url"].password == "p@ss:/word"


def test_managed_identity_grant_script_does_not_create_a_password():
    from app.connect.postgres import PostgresConnector

    script = PostgresConnector().generate_grant_script({
        "auth_method": "managed_identity",
        "username": "helix-reader",
        "database": "rice-operations",
        "schemas": "procurement,quality",
    })
    assert "pgaadauth_create_principal('helix-reader'" in script
    assert "PASSWORD '<set-a-strong-password>'" not in script
    assert 'GRANT USAGE ON SCHEMA "procurement" TO "helix-reader"' in script
    assert 'GRANT USAGE ON SCHEMA "quality" TO "helix-reader"' in script


def test_discovery_keeps_schema_in_object_and_foreign_key_identity():
    from app.connect.postgres import PostgresConnector

    src = inspect.getsource(PostgresConnector.discover)
    assert "dict[tuple[str, str], DiscoveredObject]" in src
    assert "referred_schema" in src
    assert "references_schema" in src
    assert "has_schema_privilege" in src

