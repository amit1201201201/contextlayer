"""A product's pack contains ITS meaning, not its lake-mate's.

`compile_dev_pack` resolved concepts with `WHERE c.lake_id = :l` and no product
filter, so every product in a lake compiled every OTHER product's concepts into
its own pack. It even fetched `concept_selector` on the line above and never
used it.

**Invisible until a lake had two products.** Both lakes here held exactly one
when their versions were frozen, so two correct-looking versions hid a compile
that had never once been right. The moment a second product appeared, its
0.1.0 froze 41 concepts — its own 29 plus the sibling's 12 — and publishing it
would have served another product's meaning to its consumers.

The overlay in `product_routes` had the correct predicate all along. Two
definitions of "what this product contains", one right and one wrong, is the
thing being removed here: there is now one, and this pins that there is one.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
STEWARD = CORE / "app" / "api" / "steward_routes.py"
PRODUCTS = CORE / "app" / "api" / "product_routes.py"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")


def test_there_is_exactly_one_definition_of_what_a_product_contains():
    from app.api.product_routes import PRODUCT_OVERLAY_PREDICATE

    assert "product_id = :prod" in PRODUCT_OVERLAY_PREDICATE
    assert "product_id IS NULL" in PRODUCT_OVERLAY_PREDICATE, (
        "lake-level concepts are inherited by every product; dropping them "
        "would make the pack too small instead of too large"
    )
    # The compile imports it rather than restating it.
    src = STEWARD.read_text(encoding="utf-8")
    assert "PRODUCT_OVERLAY_PREDICATE" in src, (
        "steward_routes has its own answer again"
    )


def test_the_compile_filters_by_product():
    """The specific regression: `lake_id` alone."""
    src = STEWARD.read_text(encoding="utf-8")
    i = src.index("def compile_dev_pack(")
    body = src[i : src.index("\n@router.", i)]

    sel = body[body.index("FROM helix_concepts c"):]
    sel = sel[: sel.index("ORDER BY")]
    assert "_OVERLAY_PREDICATE" in sel or "product_id" in sel, (
        "the pack still resolves every concept in the lake, so a lake with two "
        "products compiles each one's meaning into the other's pack"
    )
    assert re.search(r'"prod"\s*:\s*product_id', body), (
        "the predicate is in the SQL but nothing binds :prod"
    )


@needs_db
def test_no_version_contains_a_sibling_products_concepts():
    """The consequence, checked against real rows rather than argued.

    A version's membership must contain only concepts belonging to that
    version's product, or to no product at all (the lake layer).
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        rows = con.execute(
            sa.text(
                "SELECT vp.name AS version_of, vp.id AS version_product,"
                "       kp.name AS concept_of, count(*) AS n"
                "  FROM helix_product_version_concepts m"
                "  JOIN helix_product_versions v ON v.id = m.version_id"
                "  JOIN helix_context_products vp ON vp.id = v.product_id"
                "  JOIN helix_concepts k ON k.id = m.concept_id"
                "  JOIN helix_context_products kp ON kp.id = k.product_id"
                " WHERE kp.id <> vp.id"
                " GROUP BY 1, 2, 3"
            )
        ).mappings().all()

    if rows:
        detail = "; ".join(
            f"{r['version_of']}'s version holds {r['n']} concepts from {r['concept_of']}"
            for r in rows
        )
        pytest.fail(
            "a frozen version contains another product's meaning, so publishing "
            f"it would serve that product's concepts: {detail}. Versions frozen "
            "from a pack compiled before the product filter was added carry "
            "this and must be re-cut — the fix does not rewrite history."
        )
