"""Holding `concept.write` says you may edit meaning. It must also say WHOSE.

Before this, it did not. Verified against the running API in both directions:
a Creator could edit the Super Admin's product, and the Super Admin could edit
the Creator's. `requires()` received only an action string — it never saw the
lake, the product or the owner, so it could not have refused.

Three properties:

* The check lives in `requires()`, not on 38 routes. That function's own
  docstring is the argument: "fifty handlers each remembering to call a checker
  is fifty chances to forget". A route added later inherits the rule by writing
  the guard it would have written anyway.
* Only EDIT actions are confined. `lake.read` reaches other people's products
  on purpose — the Playground and every consumer read depend on it.
* An asset with no owner is not refused. Every asset predating this carries
  NULL, and failing closed would lock out the people who built them.
"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
DEPS = CORE / "app" / "api" / "deps.py"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")


@pytest.fixture
def dev_client(monkeypatch):
    """A client that accepts the dev identity headers.

    `app_env` defaults to `prod` — deliberately, so a deployment that forgets a
    variable is not wide open — and the header path is gated on it. Without
    this the behavioural tests below get 401 and would "pass" the moment
    somebody loosened the assertion to accept it.
    """
    from fastapi.testclient import TestClient

    from app import config

    monkeypatch.setenv("HELIX_APP_ENV", "dev")
    # NO CONTROL PLANE. The repo `.env` points at a real one, so without this
    # `get_capabilities` builds a client that calls out and every capability
    # check fails 403 — which looks exactly like the ownership refusal these
    # tests are about, and would have had me "fixing" a guard that was correct.
    monkeypatch.setenv("HELIX_PLATFORM_BASE_URL", "")
    monkeypatch.setenv("HELIX_PLATFORM_SERVICE_KEY", "")
    config.get_settings.cache_clear()
    assert config.get_settings().app_env == "dev"

    from app.main import app

    yield TestClient(app, raise_server_exceptions=False)
    config.get_settings.cache_clear()


def test_the_check_is_in_the_seam_every_write_route_already_uses():
    """If it were a separate dependency, the question would be "did all 38 get
    it?" — and the answer would drift the first time somebody added the 39th."""
    src = DEPS.read_text(encoding="utf-8")
    guard = src[src.index("def requires("):]
    guard = guard[: guard.index("\ndef get_capabilities")]
    assert "_owner_of(" in guard, "requires() does not resolve the asset's owner"
    assert "not_your_asset(" in guard, "requires() never refuses on ownership"
    assert "OWNED_ACTIONS" in guard, "the confined actions are not named"


def test_only_edit_actions_are_confined():
    """Confining `lake.read` would break the Playground, the catalogue and
    every consumer read — a different rule, not a stricter one."""
    from app.api.deps import OWNED_ACTIONS

    assert OWNED_ACTIONS == {"concept.write", "compile.run"}
    for shared in ("lake.read", "grant.manage", "model.gate", "release.approve"):
        assert shared not in OWNED_ACTIONS, (
            f"{shared} is confined to the owner; reading and administering "
            f"shared things is not an ownership question"
        )


def test_both_create_paths_record_an_owner():
    """The root cause. The column existed on both tables and neither INSERT
    named it, so there was nothing for any check to compare against."""
    src = (CORE / "app" / "api" / "build_routes.py").read_text(encoding="utf-8")
    for table in ("helix_lakes", "helix_context_products"):
        i = src.index(f"INSERT INTO {table}")
        stmt = src[i : src.index("RETURNING", i)]
        assert "owner_user_id" in stmt, f"{table} is still created ownerless"


@needs_db
def test_an_owner_may_edit_and_a_stranger_may_not(dev_client):
    """The behaviour, end to end, through the real guard."""
    import sqlalchemy as sa

    client = dev_client
    eng = sa.create_engine(_URL, future=True)

    with eng.connect() as con:
        row = con.execute(
            sa.text("SELECT k.id, k.lake_id, k.title, p.id AS pid, p.org_id, "
                    "       p.owner_user_id "
                    "  FROM helix_concepts k "
                    "  JOIN helix_context_products p ON p.id = k.product_id "
                    " WHERE k.recorded_to IS NULL LIMIT 1")
        ).mappings().first()
        if row is None:
            pytest.skip("no product concept to test against")

        owner, stranger = uuid.uuid4(), uuid.uuid4()
        con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"),
                    {"o": str(row["org_id"])})
        con.execute(sa.text("UPDATE helix_context_products SET owner_user_id = :u "
                            " WHERE id = :i"), {"u": owner, "i": row["pid"]})
        con.commit()

    def patch(as_user):
        return client.patch(
            f"/helix/api/v1/lakes/{row['lake_id']}/concepts/{row['id']}",
            json={"title": row["title"]},
            headers={"X-Helix-Org": str(row["org_id"]), "X-Helix-User": str(as_user),
                     "X-Helix-Role": "creator", "X-Helix-Scopes": "org.pwc.finance"},
        )

    try:
        assert patch(owner).status_code == 200, "the owner was refused their own product"

        r = patch(stranger)
        assert r.status_code == 403, (
            f"a stranger edited somebody else's product (HTTP {r.status_code})"
        )
        assert r.json()["error"]["code"] == "capability.not_owner", (
            "refused, but as a capability problem — which sends the caller to "
            "an admin who has nothing to give them"
        )

        # SUPER ADMIN IS NOT EXEMPT. The wildcard `*` satisfies the capability
        # half and says nothing about ownership, which is the whole point of
        # the second axis.
        r = client.patch(
            f"/helix/api/v1/lakes/{row['lake_id']}/concepts/{row['id']}",
            json={"title": row["title"]},
            headers={"X-Helix-Org": str(row["org_id"]), "X-Helix-User": str(stranger),
                     "X-Helix-Role": "super_admin", "X-Helix-Scopes": "org.pwc.finance"},
        )
        assert r.status_code == 403, "a super_admin edited a product they do not own"
    finally:
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"),
                        {"o": str(row["org_id"])})
            con.execute(sa.text("UPDATE helix_context_products SET owner_user_id = :u "
                                " WHERE id = :i"),
                        {"u": row["owner_user_id"], "i": row["pid"]})
            con.execute(sa.text("UPDATE helix_concepts SET title = :t WHERE id = :i"),
                        {"t": row["title"], "i": row["id"]})
            con.commit()


@needs_db
def test_an_ownerless_asset_stays_editable(dev_client):
    """The compatibility branch, pinned so it is visible rather than assumed —
    and so closing it is a deliberate decision somebody makes on purpose."""
    import sqlalchemy as sa

    client = dev_client
    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        row = con.execute(
            sa.text("SELECT k.id, k.lake_id, k.title, p.org_id FROM helix_concepts k "
                    "  JOIN helix_context_products p ON p.id = k.product_id "
                    " WHERE k.recorded_to IS NULL AND p.owner_user_id IS NULL LIMIT 1")
        ).mappings().first()
    if row is None:
        pytest.skip("every product now carries an owner")

    r = client.patch(
        f"/helix/api/v1/lakes/{row['lake_id']}/concepts/{row['id']}",
        json={"title": row["title"]},
        headers={"X-Helix-Org": str(row["org_id"]), "X-Helix-User": str(uuid.uuid4()),
                 "X-Helix-Role": "creator", "X-Helix-Scopes": "org.pwc.finance"},
    )
    assert r.status_code == 200, (
        "an ownerless product was refused — every asset predating this carries "
        "NULL, so this locks out the people who built them"
    )


def test_every_write_route_still_carries_the_guard():
    """The rule only reaches routes that use `requires()`. A write route that
    guards itself some other way is outside it — which is fine, and worth
    knowing about rather than discovering later."""
    api = CORE / "app" / "api"
    pat = re.compile(r"@router\.(post|patch|put|delete)\(\s*[\"']([^\"']+)[\"'](.*?)\)\s*\ndef ",
                     re.S)
    guarded = 0
    for f in sorted(api.glob("*.py")):
        for m in pat.finditer(f.read_text(encoding="utf-8")):
            if "concept.write" in m.group(3) or "compile.run" in m.group(3):
                guarded += 1
    assert guarded >= 38, (
        f"only {guarded} write routes carry an edit capability; routes have been "
        f"removed or now guard themselves another way"
    )


def test_the_screen_and_the_guard_share_one_predicate():
    """The cockpit renders controls from `can_edit`; the guard refuses from the
    same rule. If those were two implementations, one of them would eventually
    show a Generate button that 403s — which is exactly the state this replaced,
    where the rule was enforced and completely invisible."""
    from app.api.deps import may_edit_asset

    me, someone = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
    assert may_edit_asset(me, me) is True
    assert may_edit_asset(me, someone) is False
    assert may_edit_asset(me, None) is True, "an ownerless asset stays editable"

    # The guard calls it rather than re-comparing.
    guard = DEPS.read_text(encoding="utf-8")
    body = guard[guard.index("def requires("):]
    body = body[: body.index("\ndef get_capabilities")]
    assert "may_edit_asset(" in body, "requires() compares ownership its own way again"

    # And so does the overview the cockpit reads.
    prod = (CORE / "app" / "api" / "product_routes.py").read_text(encoding="utf-8")
    assert '"can_edit": may_edit_asset(' in prod, (
        "product_overview decides can_edit some other way, so the screen and "
        "the guard can drift"
    )
