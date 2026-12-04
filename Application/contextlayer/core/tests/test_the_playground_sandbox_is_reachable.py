"""Issuing a sandbox consumer must work — it is the only route onto the Playground.

TWO DEFECTS, and together they made the Playground unreachable for everybody.

1. **A lake id was written into a workspace column.** The insert passed
   `product.lake_id` into `helix_consumers.workspace_id`, which is NOT NULL and
   foreign-keyed to `platform_org_units`::

       ForeignKeyViolation: Key (workspace_id)=(33a0b9a1-…) is not present in
                            table "platform_org_units"

   No product could satisfy that, so the endpoint 500'd for every role. The
   SELECT fetched `lake_id` deliberately, so the two were conflated rather than
   mistyped: a lake is where meaning is built, an org unit is who it belongs
   to, and only the second is a tenancy scope.

2. **The guard was stricter than its own rule.** It required `grant.manage`,
   which a CREATOR does not hold — so the person who builds a product could not
   test it, on the only route in. The docstring's rule is "nobody gains
   authority they did not already have", and `lake.read` is exactly that
   authority: everyone who can read the meaning may drive it, and a CONSUMER,
   holding neither, still cannot self-issue.

Section 1 needs no database. Section 2 asks PostgreSQL whether the value the
code writes can satisfy the constraint, which is the question that was
answered wrongly.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROUTES = Path(__file__).resolve().parents[1] / "app" / "api" / "playground_routes.py"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(
    not _URL, reason="HELIX_DATABASE_URL is not set; this needs PostgreSQL."
)


def _sandbox_handler() -> str:
    src = ROUTES.read_text(encoding="utf-8")
    start = src.index("def playground_sandbox(")
    end = src.find("\n@router.", start)
    return src[start : end if end > 0 else len(src)]


def test_the_consumer_is_scoped_to_a_workspace_not_a_lake():
    body = _sandbox_handler()
    assert '"ws": product.workspace_id' in body, (
        "the sandbox consumer is not scoped to the product's workspace"
    )
    assert '"ws": product.lake_id' not in body, (
        "a lake id is being written into workspace_id again — the FK to "
        "platform_org_units cannot be satisfied by a lake"
    )


def test_a_product_with_no_workspace_is_refused_not_crashed():
    """`workspace_id` is NOT NULL, so a product without one must be told, not
    handed to the database to reject with a foreign key message."""
    body = _sandbox_handler()
    assert "product.workspace_id is None" in body
    assert "invalid_action" in body


def test_the_guard_is_the_authority_the_sandbox_hands_out():
    """`lake.read`, so the author of a product can test it.

    Asserted on the decorator text, so a revert to `grant.manage` — or a slide
    to something wider like `product.consume`, which a Consumer holds — fails
    here by name.
    """
    src = ROUTES.read_text(encoding="utf-8")
    seg = src[src.index('"/products/{product_id}/playground:sandbox"'):]
    seg = seg[: seg.index("\ndef ")]
    assert 'requires("lake.read")' in seg, "the sandbox guard is no longer lake.read"
    assert 'requires("grant.manage")' not in seg, (
        "the sandbox guard is back to grant.manage, which a Creator does not "
        "hold — the author of a product could not test it"
    )


def test_every_role_that_can_read_the_meaning_can_drive_it():
    """The capability map, rather than the route: `lake.read` must be the four
    building/reviewing roles and NOT the consumer."""
    from app.api.deps import _ROLE_ACTIONS

    def holds(role: str, cap: str) -> bool:
        # `super_admin` is `["*"]` — a wildcard, not a list of every capability.
        # A plain membership test reads that as "holds nothing", which is the
        # opposite of what it means.
        actions = _ROLE_ACTIONS[role]
        return "*" in actions or cap in actions

    for role in ("super_admin", "workspace_admin", "reviewer", "creator"):
        assert holds(role, "lake.read"), f"{role} lost lake.read"
    assert not holds("consumer", "lake.read"), (
        "a consumer must not be able to self-issue a sandbox grant"
    )


@needs_db
def test_a_product_workspace_actually_satisfies_the_foreign_key():
    """The question that was answered wrongly: can the value the code writes
    satisfy the constraint? Asked of PostgreSQL, for every product."""
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        rows = con.execute(
            sa.text(
                """
                SELECT p.name, p.workspace_id, p.lake_id,
                       (SELECT count(*) FROM platform_org_units u
                         WHERE u.id = p.workspace_id) AS ws_ok,
                       (SELECT count(*) FROM platform_org_units u
                         WHERE u.id = p.lake_id) AS lake_ok
                  FROM helix_context_products p
                """
            )
        ).mappings().all()

    if not rows:
        pytest.skip("no products to check")

    for r in rows:
        assert r["ws_ok"] == 1, (
            f"{r['name']}: workspace_id is not an org unit, so the sandbox "
            f"insert would violate fk_helix_consumers_workspace_org_unit"
        )
        # And the demonstration that the old value never could have worked.
        assert r["lake_ok"] == 0, (
            f"{r['name']}: lake_id happens to be an org unit, which would make "
            f"this test pass for the wrong reason"
        )
