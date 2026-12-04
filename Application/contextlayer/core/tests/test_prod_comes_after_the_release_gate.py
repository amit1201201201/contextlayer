"""Prod comes after the release gate, not instead of it.

FOUND BY RUNNING THE WHOLE CHAIN. `promote_to_prod` read `stage != "test"`,
which was right while `test` was the only stage a candidate could hold. The
release gate then approved candidates into `uat` — and made them
UNPROMOTABLE::

    release.not_a_candidate: Only a Test candidate can be promoted to Prod.

on a candidate somebody had just approved. Neither feature was wrong alone;
they contradicted each other, and no unit test could see it because each half
passed on its own.

`uat` is REQUIRED now rather than merely allowed. Accepting `test` as well
would leave a route to production that skips the review built to gate it, and
a gate with a bypass is a gate nobody has to use.

ONE ROW PER VERSION, whose stage moves. An earlier plan had promotion mint a
second row so UAT and Prod were separate records; `uq_helix_product_versions_
semver` is UNIQUE (org, product, version), so that needs a different version
number — and then what serves in Prod carries a different number from what was
approved. This test pins the constraint that rules it out, so the idea is not
re-attempted from the plan without meeting it.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROUTES = Path(__file__).resolve().parents[1] / "app" / "api" / "release_routes.py"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(
    not _URL, reason="HELIX_DATABASE_URL is not set; this needs PostgreSQL."
)


def _promote() -> str:
    """THE FUNCTION THAT ACTUALLY LANDS A VERSION IN PROD.

    This used to read `promote_to_prod`'s own body. The rules then moved into
    `_land_at_prod`, which BOTH doors call — the Move button and the Prod
    approval gate — and these tests failed on a change that made the gate
    stricter, not weaker. Pinning where a rule is written rather than that it
    runs is how a refactor looks like a regression.
    """
    src = ROUTES.read_text(encoding="utf-8")
    start = src.index("def _land_at_prod(")
    end = src.find("\n@router.", start)
    return src[start : end if end > 0 else len(src)]


def test_promotion_requires_an_approved_candidate():
    body = _promote()
    assert 'version.stage != "uat"' in body, (
        "promotion no longer requires a candidate approved into UAT"
    )
    assert 'version.stage != "test"' not in body, (
        "promotion is back to accepting a raw Test candidate, which skips the "
        "release gate entirely"
    )


def test_promotion_clears_the_uat_pointer():
    """One row per version whose stage moves, so leaving `current_uat_version_id`
    pointing at it would claim the product has one version in two stages."""
    body = _promote()
    assert "current_uat_version_id = NULL" in body


def test_the_release_gate_still_moves_a_candidate_to_uat():
    """The other half of the chain. If this stops writing `uat`, promotion —
    which now requires it — becomes unreachable and the product dead-ends."""
    src = ROUTES.read_text(encoding="utf-8")
    assert "SET stage = 'uat'" in src


@needs_db
def test_the_constraint_that_rules_out_minting_a_second_row():
    """`UNIQUE (org_id, product_id, version)`.

    Asserted so that the plan's discarded "promotion mints a new row" cannot be
    revived without meeting the reason it was discarded.
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        defs = [
            r[0]
            for r in con.execute(
                sa.text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    " WHERE conrelid = 'helix_product_versions'::regclass "
                    "   AND contype = 'u'"
                )
            )
        ]
    assert any(
        re.search(r"UNIQUE \(org_id, product_id, version\)", d) for d in defs
    ), f"the semver uniqueness constraint is gone: {defs}"
