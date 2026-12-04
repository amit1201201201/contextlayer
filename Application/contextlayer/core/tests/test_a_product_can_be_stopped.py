"""Stopping a VERSION must stop it serving. Reversibly.

There was no way to stop one. Serving needs an active, unrevoked grant, and
revoking is ONE-WAY — so the only available "stop" destroyed every consumer's
access and could not be undone without re-issuing and re-approving each grant
through four eyes. That is a demolition, not a switch, and an operator who
needs to stop a product for ten minutes will edit production by hand instead.

Clearing `current_prod_version_id` is not a stop either: a grant can be pinned
to a version directly, so those consumers carry on reading.

So the switch is one flag on the product, and the whole design rests on WHERE
it is read: `pep.authorise` is the single door every consumer read passes
through. Checked anywhere else, it would be as many chances to forget as there
are surfaces, and the surface that forgot would keep answering after somebody
pulled the switch.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")

ORG = "8a70d570-aa7f-4be1-8456-611370c99cf7"


def test_the_check_is_at_the_door():
    """Not in a handler. `authorise` is the one place serving is authorised."""
    src = (CORE / "app" / "gateway" / "pep.py").read_text(encoding="utf-8")
    body = src[src.index("def authorise("):]
    body = body[: body.index("\ndef ", 1)]
    assert "serving_suspended" in body, (
        "the stop switch is not read at the PEP door, so a stopped version "
        "keeps answering through whichever surface forgot to check"
    )
    # THE VERSION THE REQUEST WILL READ, not the product. A grant pinned to a
    # superseded version must be refused when THAT one is stopped.
    assert "current_prod_version_id" in body and "product_version_id" in body, (
        "the door does not resolve which version the request reads, so it "
        "cannot tell a stopped v1 from a serving v2"
    )
    assert "consumption.product_stopped" in body


def test_it_is_checked_before_the_stage():
    """A suspension is about the PRODUCT. A consumer reading Test has no more
    claim on a stopped product than one reading Prod."""
    src = (CORE / "app" / "gateway" / "pep.py").read_text(encoding="utf-8")
    body = src[src.index("def authorise("):]
    assert body.index("serving_suspended") < body.index("stage_mismatch"), (
        "the stage check runs first, so a stage mismatch masks the fact that "
        "the product is stopped and the consumer is told the wrong thing"
    )


def test_stopping_destroys_nothing():
    """The point of the flag is that grants and versions are untouched — that
    is what makes starting again one row instead of a re-approval."""
    src = (CORE / "app" / "api" / "release_routes.py").read_text(encoding="utf-8")
    body = src[src.index("def stop_version("): src.index("def start_version(")]
    for forbidden in ("revoked_at", "DELETE", "current_prod_version_id"):
        assert forbidden not in body, (
            f"stop_version touches {forbidden} — stopping must be reversible, "
            f"and anything it destroys has to be rebuilt to start again"
        )


def test_both_ends_are_ledgered():
    src = (CORE / "app" / "api" / "release_routes.py").read_text(encoding="utf-8")
    assert 'event_type="product.version.stopped"' in src
    assert 'event_type="product.version.started"' in src


def test_prod_gate_not_the_broad_one():
    """Taking Prod down is a production change of the same weight as putting
    something there. A Workspace Admin approves promotions but does not reach
    Prod, and must not be able to take it down either."""
    src = (CORE / "app" / "api" / "release_routes.py").read_text(encoding="utf-8")
    for name in ("stop_version", "start_version"):
        i = src.index(f"def {name}(")
        decorator = src[src.rindex("@router.post(", 0, i) : i]
        assert 'requires("release.prod")' in decorator, (
            f"{name} is not behind the Prod gate"
        )


@needs_db
def test_the_door_refuses_a_stopped_product():
    """The load-bearing one: `authorise` itself, not a string in a file."""
    import sqlalchemy as sa

    from app.gateway.pep import authorise

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        row = con.execute(
            sa.text("SELECT v.id, v.serving_suspended, v.product_id "
                    "  FROM helix_product_versions v "
                    " WHERE v.id = (SELECT current_prod_version_id "
                    "                 FROM helix_context_products "
                    "                WHERE current_prod_version_id IS NOT NULL LIMIT 1)")
        ).mappings().first()
    if row is None:
        pytest.skip("no serving version to stop")
    vid, pid = row["id"], row["product_id"]

    class _Session:
        """Just enough of TenantSession for the door's own query."""

        def __init__(self, con):
            self.session = con

    def set_stopped(on: bool):
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            con.execute(
                sa.text(
                    "UPDATE helix_product_versions SET serving_suspended = :on, "
                    "  suspended_at = CASE WHEN :on THEN now() END, "
                    "  suspended_by = CASE WHEN :on THEN CAST(:me AS uuid) END, "
                    "  suspended_reason = CASE WHEN :on THEN 'test' END "
                    " WHERE id = :v"
                ),
                {"on": on, "v": vid, "me": str(uuid.uuid4())},
            )
            con.commit()

    class _Principal:
        stage = "prod"

        def require(self, scope):  # noqa: ARG002
            return None

        def grant_for(self, product_id):  # noqa: ARG002
            # No version pin: the door must fall back to what the product
            # currently serves, which is the version being stopped.
            return {"stage": "prod", "scopes": ["answer:read"],
                    "id": uuid.uuid4(), "product_version_id": None}

    try:
        set_stopped(True)
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            d = authorise(_Session(con), _Principal(), product_id=pid, scope="answer:read")
        assert d.allowed is False, "a stopped version still authorised a read"
        assert d.denial_code == "consumption.product_stopped", (
            f"refused, but as {d.denial_code!r} — the consumer is told the wrong reason"
        )

        set_stopped(False)
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            d = authorise(_Session(con), _Principal(), product_id=pid, scope="answer:read")
        assert d.denial_code != "consumption.product_stopped", (
            "still refused as stopped after starting — the switch is one-way"
        )
    finally:
        set_stopped(bool(row["serving_suspended"]))


@needs_db
def test_the_table_refuses_an_unexplained_stop():
    """A stop nobody can review is the one everybody finds and cannot undo."""
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
        # NOT `LIMIT 1`. An ALREADY-stopped row carries its at/by/reason, so
        # setting the flag it already holds satisfies the CHECK and the test
        # passes without ever exercising it — a guard that reports green
        # depending on which row the database happened to return first.
        vid = con.execute(
            sa.text("SELECT id FROM helix_product_versions "
                    " WHERE NOT serving_suspended LIMIT 1")
        ).scalar()
        if vid is None:
            pytest.skip("every version is already stopped")
        with pytest.raises(Exception) as ex:
            con.execute(
                sa.text("UPDATE helix_product_versions SET serving_suspended = true "
                        " WHERE id = :v"),
                {"v": vid},
            )
        assert "suspension_is_explained" in str(ex.value)
