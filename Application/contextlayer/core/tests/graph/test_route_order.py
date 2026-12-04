"""Literal paths must outrank their parameterised siblings.

`GET /connections/{connection_id}` takes a UUID. `GET /connections/upload-limits`
is a literal on a *different router*. FastAPI matches routers in the order they
are included, and a path parameter that fails to parse **does not fall through**
to the next candidate — it answers 422. So registering the parameterised route
first silently breaks the literal one, and the symptom is a 422 on a URL that
never had a parameter in it.

These tests exist because that failure is invisible in review: both routes are
correct in isolation, and the defect lives in one line of `main.py` a hundred
lines away from either.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.graph


def test_upload_limits_still_resolves_to_its_own_handler():
    """The behaviour, asserted by making the request rather than by reading the
    route table.

    Introspection was the first attempt and it was the wrong tool: this FastAPI
    keeps included routers lazy behind `_IncludedRouter`, so `app.routes` is not
    a flat list and a walk over it reports six routes for an app that serves
    hundreds. A reader who trusts that concludes the endpoint is missing.

    `upload_limits` takes no dependencies, so this needs no database — which is
    also why a 422 here can only mean the UUID route swallowed the literal.
    """
    from fastapi.testclient import TestClient

    from app.main import app

    r = TestClient(app).get("/helix/api/v1/connections/upload-limits")
    assert r.status_code != 422, (
        "'/connections/upload-limits' was parsed as a UUID — "
        "upload_router must be included BEFORE build_router in main.py"
    )
    assert r.status_code == 200
    assert "max_files" in r.json()


def test_the_detail_route_exists_at_all():
    """The defect this page fixes.

    The Connections board linked to a detail route from the source name AND from
    the failing-test cell, the command palette linked to it too, and neither the
    frontend route nor this endpoint had ever been written. Every click landed
    on 'there is nothing at this address' — the one place an operator goes when
    a source is broken.

    An unauthenticated request proves the route is *matched* — 401 comes from
    the tenant dependency, which only runs once a route has been selected —
    rather than absent, which is the 404 the user was seeing. That needs no
    database and no fixture.

    Asserting `!= 404` rather than `== 401` deliberately: the point is that
    something is mounted here, and pinning the exact refusal would make this
    test fail the day the auth dependency changes shape, for a reason that has
    nothing to do with route registration.
    """
    from fastapi.testclient import TestClient

    from app.main import app

    r = TestClient(app).get("/helix/api/v1/connections/00000000-0000-4000-8000-000000000001")
    assert r.status_code != 404, (
        "GET /connections/{connection_id} is not registered — this is the exact "
        "404 the Connections board's own links were producing"
    )


@pytest.mark.parametrize(
    "secretish",
    ["password", "api_key", "aws_secret_access_key", "sasl_password", "sas_token", "dsn"],
)
def test_secret_shaped_config_keys_never_reach_the_detail_payload(secretish):
    """An allow-nothing-that-looks-like-a-secret filter, not a known-safe list.

    The failure modes are not symmetrical: omitting a harmless field from a
    display is cosmetic, and including a credential is a disclosure.
    """
    from app.api.build_routes import _public_config

    assert _public_config({secretish: "hunter2", "host": "db.example.com"}) == {
        "host": "db.example.com"
    }


def test_an_inline_connection_string_is_dropped_whole():
    """A URI carries its own password. Rewriting it is a parser problem with a
    disclosure as its failure mode, so the value goes rather than the userinfo."""
    from app.api.build_routes import _public_config

    got = _public_config(
        {
            "url": "postgresql://user:pw@host.neon.tech/db?sslmode=require",
            "schemas": ["public"],
        }
    )
    assert got == {"schemas": ["public"]}


def test_ordinary_config_survives():
    """The filter must not be so eager that the tab renders empty — an operator
    opens it to read host, port and schema list."""
    from app.api.build_routes import _public_config

    cfg = {"host": "db.example.com", "port": 5432, "database": "ehr", "schemas": ["public"]}
    assert _public_config(cfg) == cfg
