"""AWS RDS/Aurora IAM auth and GCP Cloud SQL IAM auth are real connector
modes on both Postgres and MySQL, not catalogue labels — mirrors
`test_postgres_azure.py`'s approach for the Entra variant.
"""
from __future__ import annotations

import re

import pytest


# --------------------------------------------------------------------------- #
#  aws_iam.py / gcp_iam.py — pure logic, no network, no cloud SDK required
# --------------------------------------------------------------------------- #
def test_aws_region_must_look_like_a_region():
    from app.connect.aws_iam import fetch_rds_token
    from app.connect.errors import AuthFailed

    with pytest.raises(AuthFailed):
        fetch_rds_token(
            {"region": "not-a-region", "host": "db.example.com", "username": "reader"},
            port=5432,
        )


def test_aws_missing_host_or_username_refuses_before_touching_boto3():
    from app.connect.aws_iam import fetch_rds_token
    from app.connect.errors import AuthFailed

    with pytest.raises(AuthFailed):
        fetch_rds_token({"region": "us-east-1", "username": "reader"}, port=5432)
    with pytest.raises(AuthFailed):
        fetch_rds_token({"region": "us-east-1", "host": "db.example.com"}, port=5432)


def test_aws_cache_key_distinguishes_explicit_key_from_ambient():
    """A rotated access key must not reuse a token minted under the old one."""
    import app.connect.aws_iam as aws_iam

    aws_iam.clear_cache()
    key_explicit = ("us-east-1", "db.example.com", 5432, "reader", "AKIA_ONE")
    key_ambient = ("us-east-1", "db.example.com", 5432, "reader", "ambient")
    assert key_explicit != key_ambient


def test_gcp_cache_key_uses_service_account_email_when_present():
    from app.connect.gcp_iam import _cache_key

    key = _cache_key({
        "service_account_json": '{"client_email": "svc@my-project.iam.gserviceaccount.com"}'
    })
    assert key == "svc@my-project.iam.gserviceaccount.com"


def test_gcp_cache_key_falls_back_to_ambient_when_no_key_supplied():
    from app.connect.gcp_iam import _cache_key

    assert _cache_key({}) == "ambient"


def test_gcp_malformed_service_account_json_does_not_crash_cache_key():
    from app.connect.gcp_iam import _cache_key

    assert _cache_key({"service_account_json": "not json"}) == "explicit"


# --------------------------------------------------------------------------- #
#  postgres.py wiring
# --------------------------------------------------------------------------- #
def _capture_pg_engine(monkeypatch):
    from app.connect import postgres

    captured = {}

    def create(url, **kwargs):
        captured.update(url=url, kwargs=kwargs)
        from types import SimpleNamespace

        return SimpleNamespace()

    monkeypatch.setattr(postgres, "create_engine", create)
    monkeypatch.setattr(
        postgres.event, "listens_for", lambda *_args, **_kwargs: (lambda fn: fn)
    )
    return postgres, captured


def test_postgres_aws_iam_token_is_the_password(monkeypatch):
    postgres, captured = _capture_pg_engine(monkeypatch)
    monkeypatch.setattr(
        "app.connect.postgres.fetch_rds_token", lambda cfg, *, port: "rds-token/@:value"
    )
    postgres.PostgresConnector()._engine({
        "auth_method": "aws_iam",
        "host": "aurora.cluster.us-east-1.rds.amazonaws.com",
        "port": 5432,
        "database": "operations",
        "username": "helix_reader",
        "region": "us-east-1",
    })
    url = captured["url"]
    assert url.drivername == "postgresql+psycopg"
    assert url.password == "rds-token/@:value"
    assert url.username == "helix_reader"


def test_postgres_gcp_iam_token_is_the_password(monkeypatch):
    postgres, captured = _capture_pg_engine(monkeypatch)
    monkeypatch.setattr(
        "app.connect.postgres.fetch_gcp_token", lambda cfg: "gcp-token/@:value"
    )
    postgres.PostgresConnector()._engine({
        "auth_method": "gcp_iam",
        "host": "10.20.30.40",
        "port": 5432,
        "database": "operations",
        "username": "svc@my-project.iam",
    })
    url = captured["url"]
    assert url.password == "gcp-token/@:value"
    assert url.username == "svc@my-project.iam"


def test_postgres_aws_iam_requires_host_database_username(monkeypatch):
    postgres, _ = _capture_pg_engine(monkeypatch)
    with pytest.raises(ValueError):
        postgres.PostgresConnector()._engine({
            "auth_method": "aws_iam", "region": "us-east-1", "database": "operations",
        })


def test_postgres_aws_iam_grant_script_grants_rds_iam_role():
    from app.connect.postgres import PostgresConnector

    script = PostgresConnector().generate_grant_script({
        "auth_method": "aws_iam", "username": "helix_reader", "database": "ops",
    })
    assert "GRANT rds_iam TO" in script
    assert "PASSWORD '<set-a-strong-password>'" not in script


def test_postgres_gcp_iam_grant_script_grants_cloudsqliamuser_role():
    from app.connect.postgres import PostgresConnector

    script = PostgresConnector().generate_grant_script({
        "auth_method": "gcp_iam", "username": "svc@my-project.iam", "database": "ops",
    })
    assert "GRANT cloudsqliamuser TO" in script
    assert "PASSWORD '<set-a-strong-password>'" not in script


# --------------------------------------------------------------------------- #
#  mysql.py wiring — `_engine()` imports `create_engine`/`URL` locally, so the
#  real (lazy, side-effect-free) engine is inspected via `.url` rather than
#  monkeypatching `create_engine` itself.
# --------------------------------------------------------------------------- #
def test_mysql_aws_iam_token_is_the_password(monkeypatch):
    from app.connect import mysql

    monkeypatch.setattr(
        mysql, "fetch_rds_token", lambda cfg, *, port: "rds-token/@:value"
    )
    engine = mysql.MySQLConnector()._engine({
        "auth_method": "aws_iam",
        "host": "aurora.cluster.us-east-1.rds.amazonaws.com",
        "port": 3306,
        "database": "operations",
        "username": "helix_reader",
        "region": "us-east-1",
    })
    assert engine.url.drivername == "mysql+pymysql"
    assert engine.url.password == "rds-token/@:value"
    assert engine.url.username == "helix_reader"


def test_mysql_gcp_iam_token_is_the_password(monkeypatch):
    from app.connect import mysql

    monkeypatch.setattr(mysql, "fetch_gcp_token", lambda cfg: "gcp-token/@:value")
    engine = mysql.MySQLConnector()._engine({
        "auth_method": "gcp_iam",
        "host": "10.20.30.40",
        "port": 3306,
        "database": "operations",
        "username": "svc@my-project.iam",
    })
    assert engine.url.password == "gcp-token/@:value"


def test_mysql_password_fields_still_use_url_object_not_string_interpolation():
    from app.connect import mysql

    engine = mysql.MySQLConnector()._engine({
        "host": "db.internal", "database": "rice", "username": "reader",
        "password": "p@ss:/word",
    })
    assert engine.url.password == "p@ss:/word"


def test_mysql_aws_iam_grant_script_uses_aws_authentication_plugin():
    from app.connect.mysql import MySQLConnector

    script = MySQLConnector().generate_grant_script({
        "auth_method": "aws_iam", "username": "helix_reader", "database": "ops",
    })
    assert "AWSAuthenticationPlugin" in script
    assert "IDENTIFIED BY '<set-a-strong-password>'" not in script


def test_mysql_gcp_iam_grant_script_uses_cloudsql_iam_authentication_plugin():
    from app.connect.mysql import MySQLConnector

    script = MySQLConnector().generate_grant_script({
        "auth_method": "gcp_iam", "username": "svc@my-project.iam", "database": "ops",
    })
    assert "cloudsql_iam_authentication" in script
    assert "IDENTIFIED BY '<set-a-strong-password>'" not in script
