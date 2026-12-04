"""You see your own work and the work of everyone below you. Never above.

**What was wrong.** Ownership narrowing was gated on `proposal.approve` alone:
hold it and the filter switched OFF entirely, hold it not and you saw only your
own. So a Workspace Admin — who holds it — browsed the Super Admin's lakes and
every product they had released to UAT and Prod.

That conflated two axes. `proposal.approve` is OVERSIGHT: whoever approves
other people's work must be able to see it, or the read-only review is
impossible. It says nothing about SENIORITY, and being senior enough to review
a Creator is not the same as being entitled to a Super Admin's portfolio.

So there is a ladder — `governance.ROLE_RANK` — and the filter narrows rather
than switching off: an approver sees their own work plus everything owned by
roles at or below them.

**The direction of the fail is deliberate.** An unknown role ranks 0, which
means it sees its own work and nobody else's. A rank that defaulted to the top
would silently hand a typo'd role the whole estate.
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


# --------------------------------------------------------------------------- #
#  The ladder itself
# --------------------------------------------------------------------------- #

def test_the_ladder_orders_the_roles_that_own_things():
    from app.autopilot.governance import rank_of

    assert rank_of("creator") < rank_of("workspace_admin") < rank_of("super_admin")
    assert rank_of("creator") < rank_of("reviewer")


def test_an_unknown_role_ranks_lowest_not_highest():
    """FAIL CLOSED. A role nobody has heard of — a typo, a role added to the
    control plane and not here — must see its own work and no one else's. A
    default at the top of the ladder would hand it the whole estate."""
    from app.autopilot.governance import rank_of, roles_above

    assert rank_of("wrokspace_admin") == 0
    assert rank_of(None) == 0
    assert "super_admin" in roles_above("nonsense")


def test_who_each_role_may_not_see():
    from app.autopilot.governance import roles_above

    assert "super_admin" in roles_above("workspace_admin")
    assert "workspace_admin" not in roles_above("workspace_admin"), (
        "a role outranks itself, so two Workspace Admins would each be blind "
        "to the other's work and neither could cover for them"
    )
    for senior in ("workspace_admin", "super_admin", "reviewer"):
        assert senior in roles_above("creator")
    assert roles_above("super_admin") == (), (
        "the top of the ladder is filtered, so nobody can see everything"
    )


def test_oversight_and_seniority_stay_separate():
    """Collapsing them would break one of the two rules.

    `APPROVER_ROLES` is unordered on purpose — a `reviewer` oversees a
    `creator` without outranking a `workspace_admin`. Deriving one from the
    other gives either a Creator seeing work they approve nothing of, or an
    approver losing sight of the work they must review.
    """
    from app.autopilot.governance import APPROVER_ROLES, ROLE_RANK

    assert isinstance(APPROVER_ROLES, frozenset)
    assert set(APPROVER_ROLES) <= set(ROLE_RANK), (
        "an approver role is missing from the ladder, so `rank_of` would give "
        "it 0 and it would lose sight of everything it approves"
    )
    assert ROLE_RANK["reviewer"] < ROLE_RANK["workspace_admin"]


# --------------------------------------------------------------------------- #
#  The rule as SQL, and as behaviour
# --------------------------------------------------------------------------- #

def test_one_filter_not_one_per_endpoint():
    """`/lakes` gained the ownership rule and `/operations/products` did not,
    so the two screens disagreed about what one person may look at."""
    src = (CORE / "app" / "api" / "platform_routes.py").read_text(encoding="utf-8")
    for fn, column in (("def list_lakes(", "l.owner_user_id"),
                       ("def products(", "p.owner_user_id")):
        body = src[src.index(fn):]
        body = body[: body.index("rows = ")]
        assert f'_portfolio_filter(' in body and column in body, (
            f"{fn.strip()} does not go through the shared portfolio filter"
        )


def test_the_owner_column_is_never_interpolated_from_a_request():
    """`column` reaches an f-string. It must only ever be a literal in this
    module — a value off the request there would be SQL injection."""
    src = (CORE / "app" / "api" / "platform_routes.py").read_text(encoding="utf-8")
    calls = src.count("_portfolio_filter(")
    assert calls == 3, f"{calls} references; a new call site needs review here"
    assert src.count('"l.owner_user_id",') == 1
    assert src.count('"p.owner_user_id",') == 1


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


@needs_db
def test_a_workspace_admin_loses_the_super_admins_lakes_and_keeps_the_creators(dev_client):
    """The reported behaviour, against the real rows.

    Uses the ACTUAL owners and their real bindings rather than inventing
    principals, because the rule is a join through `platform_role_bindings` and
    a synthetic owner with no binding would rank 0 and pass trivially.
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        owners = con.execute(sa.text(
            "SELECT l.name, l.owner_user_id, _r.key AS role "
            "  FROM helix_lakes l "
            "  JOIN platform_role_bindings _b ON _b.subject_id = l.owner_user_id "
            "   AND _b.revoked_at IS NULL "
            "  JOIN platform_roles _r ON _r.id = _b.role_id AND _r.app = 'helix'"
        )).mappings().all()

    by_role = {r["role"]: r for r in owners}
    if not {"super_admin", "creator"} <= set(by_role):
        pytest.skip("needs a super_admin-owned and a creator-owned lake")

    def lakes_seen(user_id, role):
        r = dev_client.get(
            "/helix/api/v1/lakes",
            headers={"X-Helix-Org": ORG, "X-Helix-User": str(user_id),
                     "X-Helix-Role": role, "X-Helix-Scopes": "org.pwc.finance"},
        )
        assert r.status_code == 200, r.text
        return {lake["name"] for lake in (r.json().get("lakes") or [])}

    seen = lakes_seen(uuid.uuid4(), "workspace_admin")
    assert by_role["super_admin"]["name"] not in seen, (
        "a Workspace Admin can still see the Super Admin's lake"
    )
    assert by_role["creator"]["name"] in seen, (
        "a Workspace Admin lost sight of a Creator's lake — they approve that "
        "work, and an approver who cannot see it cannot review it"
    )

    # The top of the ladder keeps everything.
    su = lakes_seen(uuid.uuid4(), "super_admin")
    assert {r["name"] for r in owners} <= su, "a Super Admin lost sight of a lake"

    # And a Creator who owns none of them sees none of them.
    assert not lakes_seen(uuid.uuid4(), "creator") & {r["name"] for r in owners}, (
        "a Creator can see somebody else's lake"
    )


@needs_db
def test_the_products_console_narrows_the_same_way(dev_client):
    """Two screens must not disagree about what one person may look at — and
    this is the one that lists UAT and Prod release state."""
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        rows = con.execute(sa.text(
            "SELECT p.name, _r.key AS role "
            "  FROM helix_context_products p "
            "  JOIN platform_role_bindings _b ON _b.subject_id = p.owner_user_id "
            "   AND _b.revoked_at IS NULL "
            "  JOIN platform_roles _r ON _r.id = _b.role_id AND _r.app = 'helix'"
        )).mappings().all()

    senior = [r["name"] for r in rows if r["role"] == "super_admin"]
    junior = [r["name"] for r in rows if r["role"] == "creator"]
    if not senior or not junior:
        pytest.skip("needs a super_admin-owned and a creator-owned product")

    r = dev_client.get(
        "/helix/api/v1/operations/products",
        headers={"X-Helix-Org": ORG, "X-Helix-User": str(uuid.uuid4()),
                 "X-Helix-Role": "workspace_admin", "X-Helix-Scopes": "org.pwc.finance"},
    )
    assert r.status_code == 200, r.text
    seen = {p["name"] for p in (r.json().get("products") or [])}

    assert not (seen & set(senior)), (
        f"a Workspace Admin still sees the Super Admin's product(s) {senior} "
        f"on the release console"
    )
    assert set(junior) <= seen, (
        "a Workspace Admin lost sight of a Creator's product, so they cannot "
        "promote or review the work routed to them"
    )
