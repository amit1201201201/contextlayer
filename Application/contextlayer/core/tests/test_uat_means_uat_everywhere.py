"""UAT is ONE environment holding TWO states. Every surface must know both.

There are three environments — Dev, UAT, Prod. There were briefly four values,
because `test` meant "in UAT, not yet approved" and wore an environment's name
to say it. That fact now lives in `helix_product_versions.approved_at`:

    stage = 'uat', approved_at IS NULL      a candidate awaiting a decision
    stage = 'uat', approved_at IS NOT NULL  approved, and serving UAT

The failure this file exists to prevent has happened four times, and it is
never "UAT looks wrong" — it is **"UAT is invisible"**, which reads to an
operator as *nothing was ever released*:

1. the Playground version picker, which labelled the candidate "TEST";
2. the product card, which matched the candidate under a heading saying UAT —
   wrong in BOTH directions, since an unapproved candidate lit the chip up;
3. `platform_routes._stage`, which fell through an approved version to
   `dev_published_at` and reported a live UAT product as **Draft**, with the
   UAT filter counting zero beside a row reading `0.1.0 uat`;
4. the version chip's label map, which let `uat` fall through to the raw
   lowercase column.

The vocabulary change adds a FIFTH way to get it wrong, and it is the reason
`test_nothing_decides_approval_from_the_stage_alone` exists: with both states
spelled `uat`, any code that asks only "is the stage uat?" now answers a
question it used to answer correctly by accident.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
PLATFORM = CORE / "app" / "api" / "platform_routes.py"
FRONTEND = CORE.parents[1] / "frontend" / "src" / "contextlayer"

ORG = "8a70d570-aa7f-4be1-8456-611370c99cf7"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")


def _stage_fn() -> str:
    src = PLATFORM.read_text(encoding="utf-8")
    i = src.index("def _stage(row)")
    return src[i : src.index("\n    products:", i)]


def test_the_approval_pointer_is_consulted():
    """`current_uat_version_id` is what the release gate actually writes. It
    answers even when the version rows are filtered away."""
    body = _stage_fn()
    assert "current_uat_version_id" in body, "the UAT pointer is ignored"

    src = PLATFORM.read_text(encoding="utf-8")
    sel = src[src.index("SELECT p.id"): src.index("def _stage(row)")]
    assert "current_uat_version_id" in sel, (
        "`_stage` reads a column the query never selected"
    )


def test_no_stage_map_still_knows_the_fourth_value():
    """A label map keyed on `test` is now a map with a dead entry — and worse,
    a map whose author still believes there are four environments."""
    for path in (PLATFORM, CORE / "app" / "api" / "release_routes.py"):
        code = "\n".join(
            ln for ln in path.read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith("#")
        )
        assert not re.search(r'"test"\s*:\s*"UAT"', code), (
            f"{path.name} still maps a `test` stage to a label; there are three "
            f"environments and `test` is not one of them"
        )


@pytest.mark.skipif(not FRONTEND.exists(), reason="frontend tree not present")
def test_the_frontend_has_one_definition_and_uses_it():
    ui = (FRONTEND / "components" / "ui.tsx").read_text(encoding="utf-8")
    assert "export const stageLabel" in ui
    assert "export const stageApproved" in ui
    assert re.search(r"uat:\s*'UAT'", ui), "the label map has forgotten UAT"
    assert not re.search(r"test:\s*'UAT'", ui), (
        "the label map still carries a `test` stage — it no longer exists"
    )

    # And the screens that decide from a stage import it rather than re-deriving.
    for rel in ("pages/lake/TabProducts.tsx", "pages/lake/ProductPlayground.tsx"):
        src = (FRONTEND / rel).read_text(encoding="utf-8")
        assert "stageApproved" in src, f"{rel} does not use the shared rule"


@pytest.mark.skipif(not FRONTEND.exists(), reason="frontend tree not present")
def test_nothing_decides_approval_from_the_stage_alone():
    """**THE NEW FAILURE MODE, and the reason the signature takes two.**

    A candidate and an approved build now share `stage === 'uat'`. So
    `stageApproved(v.stage)` — which used to be correct — is now a function
    that returns `false` for every approved UAT version, because the argument
    carrying the answer was not passed. Nothing throws. The screen simply says
    "awaiting approval" about a version that shipped days ago.

    TypeScript will not catch it: the second parameter is optional, and it has
    to be, because `prod` genuinely needs no second argument.

    So every call site is checked for one, here, by counting arguments.
    """
    offenders: list[str] = []
    for path in sorted(FRONTEND.rglob("*.tsx")):
        src = path.read_text(encoding="utf-8")
        code = "\n".join(
            ln for ln in src.splitlines() if not ln.lstrip().startswith(("//", "*", "/*"))
        )
        for call in re.finditer(r"stageApproved\(([^)]*)\)", code):
            args = call.group(1)
            if "," not in args:
                offenders.append(f"{path.name}: stageApproved({args})")
    assert not offenders, (
        "these call sites ask whether a version is approved using only its "
        "stage, which now says nothing — an approved UAT build will report as "
        "still awaiting review:\n  " + "\n  ".join(offenders)
    )


@needs_db
def test_an_approved_version_is_not_reported_as_draft():
    """The consequence, against real rows: a product whose version sits at
    `uat` must not come back as Draft."""
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        rows = con.execute(
            sa.text("SELECT p.name, p.current_uat_version_id, p.current_prod_version_id,"
                    "       p.dev_published_at, v.stage, v.promoted_at, v.approved_at"
                    "  FROM helix_context_products p"
                    "  JOIN helix_product_versions v ON v.product_id = p.id"
                    " WHERE v.stage = 'uat'")
        ).mappings().all()
    if not rows:
        pytest.skip("no product currently sits at UAT")

    for r in rows:
        # Mirrors `_stage`: prod wins, then UAT, then dev, then draft.
        stage = ("prod" if r["current_prod_version_id"]
                 else "uat" if (r["current_uat_version_id"] or not r["promoted_at"])
                 else "dev" if r["dev_published_at"] else "draft")
        assert stage != "draft", (
            f"{r['name']} holds a version at stage 'uat' and still derives as "
            f"Draft — the release console would show it as never released"
        )


@needs_db
def test_a_candidate_and_an_approved_build_are_told_apart():
    """BOTH states exist at `uat`, and the column that separates them is real.

    If `approved_at` were ever dropped or left unwritten, this passes silently
    while every candidate in the estate reads as approved — which is the UAT
    gate deleted, not merely mis-rendered. So the assertion is that the
    database can still answer the question at all.
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        cols = {r[0] for r in con.execute(sa.text(
            "SELECT column_name FROM information_schema.columns "
            " WHERE table_name = 'helix_product_versions'"))}
        assert "approved_at" in cols, (
            "`approved_at` is gone — with both states spelled `uat`, nothing "
            "distinguishes an unreviewed candidate from an approved release"
        )

        # And a version in Prod cannot claim it skipped the gate.
        bad = con.execute(sa.text(
            "SELECT count(*) FROM helix_product_versions "
            " WHERE stage = 'prod' AND approved_at IS NULL")).scalar()
        assert bad == 0, f"{bad} version(s) are live in Prod having never cleared UAT"


def test_the_approval_gate_is_named_from_the_decision_not_the_stage():
    """**THE BUG A BROWSER FOUND AND THE TEST SUITE DID NOT.**

    `/release/requests` tells My Work which gate each pending request is, and
    the card renders "Dev → UAT" or "UAT → Prod" plus a matching button from
    it. It derived that as `stage == 'uat'`, which was right only while an
    undecided candidate sat at a different stage.

    With one stage for both states, every UAT request started reporting itself
    as a Prod request: the card offered **"Approve into Prod"** for a candidate
    nobody had reviewed. The endpoint behind the button was correct — it
    dispatches on `approved_at` and would have landed the version in UAT — so
    nothing failed, nothing 500'd, and no test noticed. The screen simply named
    the wrong destination, which is the worst kind of wrong for a control whose
    entire job is to tell an approver what they are agreeing to.

    Pinned as a source assertion because the alternative is a full request
    fixture, and what actually broke was one expression.
    """
    src = (CORE / "app" / "api" / "release_routes.py").read_text(encoding="utf-8")
    i = src.index("def list_release_requests")
    body = src[i : i + 4000]
    assert '"gate": "prod" if r["approved_at"] is not None else "uat"' in body, (
        "the release queue no longer names its gate from `approved_at`. If it "
        "reads the stage instead, every UAT approval card will say 'Approve "
        "into Prod' about a version nobody has reviewed."
    )


@pytest.mark.skipif(not FRONTEND.exists(), reason="frontend tree not present")
def test_no_screen_decides_from_a_version_stage_alone():
    """**A VERSION'S `stage` NO LONGER ANSWERS "was this approved?".**

    This is the third time the same mistake has shipped, and it never looks
    like a bug in review — the expression is unchanged and still reads
    correctly. What changed underneath it is that `uat` used to mean "a
    decision was taken", because an undecided candidate sat at `test`. Once
    both states became one environment, every `v.stage === 'uat'` quietly
    started admitting candidates:

    * `ReleaseTrack` rendered "Approved into UAT" on the same card as "Waiting
      on approval", telling the maker two opposite things about one version.
    * `Operations.versionsAt` listed unapproved candidates in the UAT tab —
      reverting a fix whose comment, still sitting above it, said "APPROVED
      ONLY … showing it here said a version was in UAT before anybody had
      agreed to it".
    * The Move column then read "Pending" from that candidate's UAT request and
      printed it under "Move UAT to Prod" — a promotion nobody had asked for.

    So the rule is mechanical: a comparison against a VERSION's stage (`.stage
    === 'uat'`) must have `approved_at` within sight of it. A bare `stage ===
    'uat'` on a tab variable is fine and is not matched — the dot is what
    distinguishes "this version's stage" from "the tab I am on".
    """
    offenders: list[str] = []
    for path in sorted(FRONTEND.rglob("*.tsx")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, ln in enumerate(lines):
            code = ln.split("//")[0]
            if not re.search(r"\.stage\s*===\s*'uat'", code):
                continue
            # The decision may be spelled across a few lines — a ternary, a
            # multi-line filter. Look at the neighbourhood, not the one line.
            near = "\n".join(lines[max(0, i - 2):i + 3])
            if "approved_at" in near:
                continue
            offenders.append(f"{path.name}:{i + 1}  {ln.strip()[:88]}")
    assert not offenders, (
        "these compare a version's stage to 'uat' without consulting "
        "`approved_at`, so an unapproved candidate reads as approved:\n  "
        + "\n  ".join(offenders)
    )


@needs_db
def test_every_version_payload_ships_approved_at_with_the_stage(client=None):
    """**A screen given `stage` and not `approved_at` has to guess.**

    And it guesses wrong in the dangerous direction: both states are `uat`, so
    an unapproved candidate reads as a released version.

    This shipped. `list_versions` — the endpoint behind the product's Release
    track — selected `stage` and `promoted_at` and not `approved_at`, so the
    field arrived `undefined` on every version and an APPROVED release rendered
    with a "candidate" badge and a "Submit for approval to UAT" button under
    it. The screen was correct about everything except the one fact it was
    never told.

    So the rule is on the PAYLOAD, not the screen: anywhere a version's stage
    is returned, its approval must travel with it. Checked by reading the route
    modules, because the alternative is one fixture per endpoint and this is a
    property of all of them.
    """
    import re as _re

    api_dir = CORE / "app" / "api"
    offenders: list[str] = []
    for path in sorted(api_dir.glob("*_routes.py")):
        src = path.read_text(encoding="utf-8")
        for m in _re.finditer(r'"stage":\s*(v|r)\.stage', src):
            line_no = src[:m.start()].count("\n") + 1
            # The dict this sits in. Generous, because these literals carry long
            # explanatory comments between their fields.
            block = src[max(0, m.start() - 1600):m.start() + 1600]

            # A VERSION PAYLOAD, NOT ANY PAYLOAD WITH A STAGE. A consumption
            # grant carries a stage and has no approval of its own; the MCP
            # catalogue reports whatever is serving Prod, which is approved by
            # construction. Flagging those would train the next reader to
            # ignore this test, which is worse than not having it. A version is
            # recognisable by the fields only a version has.
            if not any(k in block for k in ('"frozen_at"', '"promoted_at"',
                                            '"serving_suspended"')):
                continue
            # THE PAYLOAD KEY, not the word. `v.approved_at` in the SELECT a
            # few lines up satisfied a bare substring check, so deleting the
            # response field left this test green — measured.
            if '"approved_at":' in block:
                continue
            offenders.append(f"{path.name}:{line_no}")
    assert not offenders, (
        "these return a version's `stage` without its `approved_at`, so the "
        "screen reading them cannot tell an approved release from a candidate "
        "awaiting one:\n  " + "\n  ".join(offenders)
    )


@needs_db
def test_the_version_endpoints_actually_return_approved_at(dev_client_fixture=None):
    """**A payload key is not proof the query fetched the column.**

    The static check above reads the response literal. It cannot see the SELECT
    that feeds it — and adding `"approved_at": v.approved_at` to a payload whose
    query never asked for the column is a 500 at request time, not a failure at
    import:

        AttributeError: Could not locate column in row for column 'approved_at'

    That shipped, twice in one sitting: once here and once on the share list.
    The only thing that catches it is calling the endpoint, so this does.
    """
    import os as _os

    import sqlalchemy as sa
    from fastapi.testclient import TestClient

    from app import config

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
        row = con.execute(sa.text(
            "SELECT id FROM helix_context_products LIMIT 1")).first()
    if row is None:
        pytest.skip("no product to read")

    _os.environ["HELIX_APP_ENV"] = "dev"
    _os.environ["HELIX_PLATFORM_BASE_URL"] = ""
    config.get_settings.cache_clear()
    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    headers = {"X-Helix-Org": ORG, "X-Helix-User": "00000000-0000-4000-8000-0000000000aa",
               "X-Helix-Role": "super_admin", "X-Helix-Scopes": "org.pwc.finance"}
    try:
        # EVERY ENDPOINT THAT RETURNS A VERSION, not one of them. The first
        # pass checked only `/versions` — so removing the column from
        # `/overview`'s query left the guard green while the product page
        # 500'd. A runtime test is only worth its runtime if it calls the
        # routes that actually broke.
        for path in (f"/helix/api/v1/products/{row[0]}/versions",
                     f"/helix/api/v1/products/{row[0]}/overview",
                     f"/helix/api/v1/products/{row[0]}/consumer-lineage"):
            res = client.get(path, headers=headers)
            assert res.status_code == 200, f"{path} -> {res.status_code}: {res.text[:200]}"
            versions = res.json().get("versions") or []
            if not versions:
                continue
            assert "approved_at" in versions[0], (
                f"{path} returns a version without `approved_at`; the Release "
                f"track cannot tell an approved release from a candidate and "
                f"draws the submit control over both: {sorted(versions[0])}"
            )
    finally:
        config.get_settings.cache_clear()
