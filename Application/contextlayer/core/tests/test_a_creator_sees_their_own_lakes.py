"""A Creator's portfolio is their own lakes, not the workspace's.

Scope was already applied here and was already correct: every lake sits under
`org.pwc.finance` and so does the Creator's binding, so all of them were
genuinely inside their scope. What scope cannot express is that sharing a
workspace with the Super Admin is not a reason to browse their lake.

So there is a fourth layer, and its axis is OVERSIGHT rather than seniority:
whoever approves other people's work has to be able to see it. `proposal.approve`
is exactly that set — workspace_admin, reviewer, and super_admin through the
`*` wildcard — while a Creator holds `proposal.open` instead, deliberately.

Filtering the approvers too would have left them unable to open the product
they are being asked to approve, which is the whole point of the read-only
review. That was the choice, and it was made explicitly.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
PLATFORM = CORE / "app" / "api" / "platform_routes.py"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")

ORG = "8a70d570-aa7f-4be1-8456-611370c99cf7"


@pytest.fixture
def dev_client(monkeypatch):
    from fastapi.testclient import TestClient

    from app import config

    monkeypatch.setenv("HELIX_APP_ENV", "dev")
    monkeypatch.setenv("HELIX_PLATFORM_BASE_URL", "")
    monkeypatch.setenv("HELIX_PLATFORM_SERVICE_KEY", "")
    config.get_settings.cache_clear()

    from app.main import app

    yield TestClient(app, raise_server_exceptions=False)
    config.get_settings.cache_clear()


def test_the_question_is_asked_without_raising():
    """`require_capability` raises, which is right for a guard and wrong for a
    listing — "all lakes or only mine" is a branch, not a refusal, and
    try/except around it would be exception control flow.

    Asked in `_portfolio_filter` now, which both portfolios call. Pinned at
    `list_lakes` this failed when the rule was shared rather than duplicated —
    reading a refactor as a regression.
    """
    from app.autopilot.governance import holds_capability, require_capability  # noqa: F401

    src = PLATFORM.read_text(encoding="utf-8")
    body = src[src.index("def _portfolio_filter("):]
    body = body[: body.index(chr(10) + "@router.")]
    assert "holds_capability(" in body
    assert "proposal.approve" in body, "the oversight capability is not named"
    assert "require_capability(" not in body, (
        "the listing raises instead of branching, so a Creator gets a 403 "
        "where they should get their own lakes"
    )


def test_the_wildcard_still_wins():
    """`super_admin` is `['*']`. A membership test that forgot the wildcard
    would filter the one role that must see everything."""
    from app.autopilot.governance import ActingPrincipal, holds_capability
    from app.db.session import Principal

    def acting(role, caps):
        # `user_id` is a property off the wrapped Principal, not a field —
        # ActingPrincipal is built only by `resolve()` in real code.
        return ActingPrincipal(
            principal=Principal(org_id=uuid.uuid4(), user_id=uuid.uuid4()),
            role=role, capabilities=frozenset(caps),
        )

    star = acting("super_admin", {"*"})
    assert holds_capability(star, "proposal.approve") is True
    assert holds_capability(star, "anything.at.all") is True

    creator = acting("creator", {"proposal.open", "concept.write"})
    assert holds_capability(creator, "proposal.approve") is False

    assert holds_capability(acting("x", set()), "proposal.approve") is False, "no capabilities at all must not read as oversight"


@needs_db
def test_a_creator_loses_a_lake_they_do_not_own_and_an_approver_does_not(dev_client):
    """The behaviour, against real rows. Owners are set and put back."""
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        rows = con.execute(
            sa.text("SELECT name, owner_user_id FROM helix_lakes ORDER BY name LIMIT 2")
        ).mappings().all()
    if len(rows) < 2:
        pytest.skip("needs two lakes to tell the filter apart")

    mine, theirs = rows[0]["name"], rows[1]["name"]
    me, them = uuid.uuid4(), uuid.uuid4()

    def set_owner(lake, owner):
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            con.execute(sa.text("UPDATE helix_lakes SET owner_user_id = :u WHERE name = :n"),
                        {"u": owner, "n": lake})
            con.commit()

    def visible(uid, role):
        r = dev_client.get(
            "/helix/api/v1/lakes",
            headers={"X-Helix-Org": ORG, "X-Helix-User": str(uid),
                     "X-Helix-Role": role, "X-Helix-Scopes": "org.pwc.finance"},
        )
        return {l["name"] for l in (r.json().get("lakes") or [])}

    try:
        set_owner(mine, me)
        set_owner(theirs, them)

        seen = visible(me, "creator")
        assert mine in seen, "a Creator cannot see their own lake"
        assert theirs not in seen, (
            "a Creator can still see a lake owned by somebody else"
        )

        for role in ("workspace_admin", "super_admin"):
            seen = visible(uuid.uuid4(), role)
            assert theirs in seen and mine in seen, (
                f"{role} lost sight of a lake — an approver who cannot see a "
                f"product cannot review what they are approving"
            )
    finally:
        for row in rows:
            set_owner(row["name"], row["owner_user_id"])


@needs_db
def test_an_ownerless_lake_stays_visible(dev_client):
    """The compatibility branch, pinned. `owner_user_id` is written only on
    lakes created since it was added; hiding every older one from everyone at
    once is how a control gets reverted rather than kept."""
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        n = con.execute(
            sa.text("SELECT count(*) FROM helix_lakes WHERE owner_user_id IS NULL")
        ).scalar()
    if not n:
        pytest.skip("every lake now carries an owner")

    r = dev_client.get(
        "/helix/api/v1/lakes",
        headers={"X-Helix-Org": ORG, "X-Helix-User": str(uuid.uuid4()),
                 "X-Helix-Role": "creator", "X-Helix-Scopes": "org.pwc.finance"},
    )
    assert len(r.json().get("lakes") or []) >= n, (
        "ownerless lakes were hidden from a Creator who owns nothing, which "
        "empties the portfolio for everyone who predates ownership"
    )


def test_the_products_console_narrows_the_same_way():
    """`/lakes` gained ownership narrowing and `/operations/products` did not,
    so a Creator who owned nothing saw zero lakes and still saw every product
    in the workspace — two screens disagreeing about what one person may look
    at, and the looser one was the one listing release state.

    THE SAME WAY now means the same FUNCTION. Two copies of the rule is what
    let them diverge in the first place, so what is pinned here is that both
    call it — not that each spells it out.
    """
    src = PLATFORM.read_text(encoding="utf-8")
    body = src[src.index("def products("):]
    body = body[: body.index(chr(10) + "def ", 1)]
    assert "_portfolio_filter(" in body, (
        "the products console does not narrow by owner at all"
    )
    assert "p.owner_user_id" in body, "it narrows on the wrong column"


def test_stopping_a_product_is_not_a_creators_to_do():
    """Start/Stop sits behind `release.prod`, which a Creator does not hold.
    Verified against the running API: creator 403, workspace_admin 200."""
    from app.autopilot.governance import MANAGEMENT_CAPABILITIES

    from app.api.deps import _ROLE_ACTIONS

    accepted = set(MANAGEMENT_CAPABILITIES["release.prod"])
    assert not (accepted & set(_ROLE_ACTIONS["creator"])), (
        "a Creator can reach the Prod gate, so they could stop a live product"
    )
    assert accepted & set(_ROLE_ACTIONS["workspace_admin"]), (
        "a Workspace Admin cannot start or stop a product in their workspace"
    )
