"""Operations must show the release stage, not the catalogue-visibility flag.

`helix_context_products.listing_state` is `draft | published | deprecated |
archived` — whether a product appears on the shelf. `/operations/products`
serialises it under the key **`lifecycle`**, and the release console rendered it
in a column headed **"Lifecycle"**.

It is the only place in the product where that word means that column, and it
carries no notion of Dev, UAT or Prod. So the release console — the screen whose
whole job is releases — had no stage axis at all, and a product appeared on it
the instant its row existed.

The two genuinely disagree. Observed on this database: *Order Intelligence* is
serving in production (`current_prod_version_id` set) while its `listing_state`
is still `draft`. The old column showed "draft" about something live.

`stage` is derived rather than stored: every input already exists, and a fifth
column recording a state implied by four others is a column that drifts from
them.

**`uat` is a label, not a stored value.** The schema's stage domain is
`test | prod` and `helix_product_versions` carries a CHECK. Introducing a real
`uat` value would reach the stage CHECK, the grant-stage regex, the PEP's stage
matching, the promotion guard and `_next_version` — to say a different word on
one screen. `connect/mcp_registry.py` has hard-coded `"deployment_env": "UAT"`
all along, so the label is what everything outside the schema already uses.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROUTES = (ROOT / "app" / "api" / "platform_routes.py").read_text(encoding="utf-8")


def _products_handler() -> str:
    start = ROUTES.index('@router.get("/operations/products"')
    nxt = ROUTES.find("\n@router.", start + 1)
    return ROUTES[start : nxt if nxt != -1 else len(ROUTES)]


def test_the_payload_reports_a_stage() -> None:
    body = _products_handler()
    assert '"stage": stage' in body and '"stage_label": label' in body, (
        "/operations/products no longer reports a stage, so the release "
        "console has nothing to show but `listing_state`"
    )


def test_the_stage_is_derived_from_all_four_inputs() -> None:
    """Each branch answers a different question; dropping one silently merges
    two stages into one."""
    body = _products_handler()
    for marker, why in (
        ("current_prod_version_id", "serving in Prod"),
        ("dev_published_at", "published to Dev"),
        # THE UAT OCCUPANT, whichever state it is in. This asserted the
        # literal `stage"] == "test"` once, which pinned a spelling and
        # missed the bug: approval moved a version to `uat`, so matching
        # `test` alone made every APPROVED version invisible and reported a
        # live UAT product as Draft. The test passed throughout.
        #
        # There is now ONE stage for both states -- a candidate and an
        # approved build are both in UAT -- so the derivation matches the
        # stage and lets `approved_at` say which. Still asserted as a
        # marker rather than a spelling: what matters is that the branch
        # for "a version is sitting in UAT" has not been dropped.
        ('== "uat"', "a version occupying UAT, approved or frozen"),
        ("current_uat_version_id", "the pointer the release gate actually sets"),
        ("promoted_at", "a candidate that has NOT yet been promoted"),
    ):
        assert marker in body, f"the stage derivation stopped considering {why}"


def test_promotability_is_answered_per_version_not_per_product() -> None:
    """Serving and promotable are not exclusive, and neither are the two
    pre-prod states.

    This used to pin `candidate_version_id` — ONE value, the first version at
    `test` or `uat` — on the reasoning that the console should not re-derive
    the promotable version and disagree with the server. It disagreed anyway,
    because a product can hold both at once: v1 approved into UAT and awaiting
    Prod, v2 frozen and awaiting the UAT gate. The single value named v2, the
    Move column compared the v1 row against it, and the control vanished from
    the only row entitled to it.

    A single-valued answer to a question with two answers is worse than no
    answer: it is confidently wrong, and it silently promoted the other
    version. So the field is gone and the facts live on each version.
    """
    body = _products_handler()
    assert '"candidate_version_id"' not in body, (
        "the single-valued candidate is back; it cannot name both a version "
        "awaiting UAT and one awaiting Prod, and the console reads it per row"
    )
    for key in ('"stage"', '"promoted_at"', '"pending_request_id"'):
        assert key in body, (
            f"versions no longer carry {key}, so the console cannot tell a "
            f"promotable row from one already asked for without re-deriving it"
        )


def test_existing_keys_are_not_moved() -> None:
    """Six components read this endpoint: Operations, Consumers, LakePortfolio,
    TabOverview, TabProducts and TabRelease. The stage work was additive."""
    body = _products_handler()
    for key in ('"lifecycle"', '"lake"', '"lake_id"', '"versions"',
                '"owns_meaning_layer"', '"current_prod_version_id"'):
        assert key in body, f"{key} disappeared from /operations/products"


def test_the_console_does_not_render_listing_state(frontend_src: Path) -> None:
    """The Stage COLUMN is gone, and that is not a regression.

    The console split into UAT and Prod tabs, so every row under a tab is at
    that tab's stage and a column repeating it down the page said nothing. What
    this test has always been about survives: `lifecycle` is `listing_state`,
    the catalogue-visibility flag, and it must never be rendered as though it
    were the release stage. A product can be serving in Prod while its listing
    is still `draft` — observed on this database — and showing the second under
    the heading of the first is how somebody reads "draft" about something live.

    The payload still carries `stage` (asserted above); it drives which tab a
    product appears under rather than a column.
    """
    ops = (frontend_src / "pages" / "areas" / "Operations.tsx").read_text(encoding="utf-8")
    assert "p.lifecycle" not in ops, (
        "`listing_state` is being rendered in the release console again -- it "
        "is the catalogue flag, not the release stage"
    )
    # The tabs are the stage axis now, so they must still exist.
    assert "CONSOLE_STAGES" in ops and "'uat'" in ops and "'prod'" in ops, (
        "the console lost its stage axis entirely"
    )
