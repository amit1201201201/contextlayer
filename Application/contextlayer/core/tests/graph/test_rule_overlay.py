"""A product's own decision rules, over the ones its lake shares.

`helix_decision_rules` has carried `product_id` since the overlay landed, so
making Rules product-scoped looked like a route-parameter job. It was not: the
uniqueness rule was

    uq_helix_decision_rules_key  UNIQUE (org_id, lake_id, key)

with no `product_id` in it — and an override at the same key **is** the whole
point of an overlay. The column was added and the constraint governing it was
not, which is the quiet half of a partial migration: everything reads as
supported right up until somebody tries the one operation the feature exists for.

`NULLS NOT DISTINCT` is the other half. Postgres treats NULLs as distinct in a
unique index by default, so widening the index naively would have let two
*shared* rules share a key — swapping a constraint that worked for one that
silently permits duplicate shared meaning.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph


def test_the_uniqueness_rule_includes_product_and_folds_nulls(app_engine):
    """Read from the live database, not from the migration source.

    A migration that ran on a developer's machine and not on the deployed one
    is exactly the failure this is meant to catch, and reading the .py file
    would pass in both cases.
    """
    with app_engine.connect() as c:
        ddl = c.execute(
            T("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_helix_decision_rules_key'")
        ).scalar()

    assert ddl, "uq_helix_decision_rules_key is missing entirely"
    assert "product_id" in ddl, (
        "without product_id in the key a product cannot hold its own version of "
        "a lake's rule — which is what the overlay is for"
    )
    assert "NULLS NOT DISTINCT" in ddl, (
        "without it, two lake-level rules (both product_id NULL) stop colliding "
        "and the shared layer can hold duplicates at one key"
    )


def test_a_product_may_override_but_the_shared_layer_may_not_duplicate(app_engine):
    """The behaviour, on a scratch table carrying the same index.

    Isolated from `helix_decision_rules` deliberately: that table's NOT NULLs
    and foreign keys would need a concept, a lake and a product to exist, and
    none of that is what is under test here.
    """
    org = lake = product = str(uuid.uuid4())
    conn = app_engine.connect()
    tx = conn.begin()
    try:
        conn.execute(T("CREATE TEMP TABLE probe (org uuid, lake uuid, product uuid, key text)"))
        conn.execute(
            T("CREATE UNIQUE INDEX ON probe (org, lake, product, key) NULLS NOT DISTINCT")
        )

        def insert(product_id):
            sp = conn.begin_nested()
            try:
                conn.execute(
                    T("INSERT INTO probe VALUES (:o, :l, :p, 'r')"),
                    {"o": org, "l": lake, "p": product_id},
                )
                sp.commit()
                return True
            except Exception:
                sp.rollback()
                return False

        assert insert(None) is True, "a shared rule must be insertable"
        assert insert(product) is True, "a product must be able to override it at the same key"
        assert insert(None) is False, "a second SHARED rule at that key must be refused"
        assert insert(product) is False, "a second override for the same product must be refused"
    finally:
        tx.rollback()
        conn.close()


def test_the_read_path_resolves_product_over_shared():
    """One rule per key, not the product's beside the lake's.

    A steward looking at a product's rules should see the rule that governs
    them — showing both and leaving the resolution to the reader is how two
    thresholds end up in one screenshot during an incident.
    """
    import inspect

    from app.api import rule_routes

    src = inspect.getsource(rule_routes.list_rules)
    assert "r.product_id IS NULL OR r.product_id = :pid" in src
    assert "resolved" in src, "the two layers must be collapsed to one row per key"
    assert '"scope": "product" if r.product_id else "lake"' in src, (
        "each row must say which layer it came from, or a steward cannot tell "
        "an inherited rule from one this product owns before editing it"
    )


def test_writing_targets_the_layer_it_was_asked_for():
    import inspect

    from app.api import rule_routes

    src = inspect.getsource(rule_routes.upsert_rule)
    assert "product_id: uuid.UUID | None = None" in src
    assert "ON CONFLICT (org_id, lake_id, product_id, key)" in src, (
        "the conflict target must match the widened index, or an override "
        "collides with the shared rule it is meant to override"
    )
    assert "product_id IS NOT DISTINCT FROM :pid" in src, (
        "finding the existing row must distinguish layers, or a product edit "
        "silently updates the lake's rule"
    )
