"""Assertion 4 of the tenancy suite: a cross-org read returns **zero rows**.

Separated from ``test_tenancy.py`` because this one needs real rows in a real
tenant table, so it runs after the lineage is applied. It is the assertion the
whole isolation design exists to make true, and the only one that exercises the
path end to end: two orgs, two rows, one table, one policy.

The negative control at the end matters as much as the positive case. A test
that only asserts "org A sees its own row" passes just as happily against a
table with RLS switched off entirely, because org A would see *both* rows and
its own is among them. So the assertion is on the **count**, and the control
proves the fixture actually wrote two rows.
"""
from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

pytestmark = [pytest.mark.conformance, pytest.mark.requires_db]

WORKSPACE_A = UUID("aaaaaaaa-1111-4000-8000-000000000001")
WORKSPACE_B = UUID("bbbbbbbb-1111-4000-8000-000000000002")


@pytest.fixture
def two_org_lakes(owner_engine: Engine, org_a: UUID, org_b: UUID):
    """Seed one lake per org, as the owner, then clean up.

    Written through the OWNER connection deliberately: the fixture must be able
    to place rows in both orgs, which the application role cannot do — and that
    inability is itself the thing under test.
    """
    lake_a, lake_b = uuid4(), uuid4()
    # A lake belongs to a real workspace now (fk_helix_lakes_workspace_org_unit), so each org gets one.
    with owner_engine.begin() as c:
        made_orgs = [o for o in (org_a, org_b) if c.execute(text(
            "INSERT INTO platform_organizations (id, name) VALUES (:o, :n) ON CONFLICT (id) DO NOTHING RETURNING id"),
            {"o": o, "n": f"Isolation {o}"}).scalar()]
        made_units = [w for o, w, k in ((org_a, WORKSPACE_A, "ws_a"), (org_b, WORKSPACE_B, "ws_b"))
                      if c.execute(text(
                          "INSERT INTO platform_org_units (id, org_id, kind, key, name, scope_path, status) "
                          "VALUES (:w, :o, 'workspace', CAST(:k AS citext), CAST(:k AS text), text2ltree(CAST(:k AS text)), 'active') "
                          "ON CONFLICT (id) DO NOTHING RETURNING id"), {"w": w, "o": o, "k": k}).scalar()]
    insert = text(
        """
        INSERT INTO helix_lakes
            (id, org_id, workspace_id, key, name, scope_path, status)
        VALUES
            (:id, :org, :ws, :key, :name, text2ltree(:scope), 'active')
        """
    )
    with owner_engine.begin() as c:
        c.execute(insert, {"id": lake_a, "org": org_a, "ws": WORKSPACE_A,
                           "key": "iso-a", "name": "Isolation A",
                           "scope": "org_a.ws_a.lake_iso_a"})
        c.execute(insert, {"id": lake_b, "org": org_b, "ws": WORKSPACE_B,
                           "key": "iso-b", "name": "Isolation B",
                           "scope": "org_b.ws_b.lake_iso_b"})
    yield lake_a, lake_b
    with owner_engine.begin() as c:
        c.execute(text("DELETE FROM helix_lakes WHERE id IN (:a, :b)"),
                  {"a": lake_a, "b": lake_b})
        for w in made_units:
            c.execute(text("DELETE FROM platform_org_units WHERE id = :w"), {"w": w})
        for o in made_orgs:
            c.execute(text("DELETE FROM platform_organizations WHERE id = :o"), {"o": o})


def test_cross_org_read_returns_zero_rows(
    app_engine: Engine, two_org_lakes, org_a: UUID, org_b: UUID
) -> None:
    lake_a, lake_b = two_org_lakes

    with app_engine.connect() as c:
        with c.begin():
            c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

            # negative control first: the fixture really did write two rows,
            # so a passing test below is isolation and not an empty table.
            visible = c.execute(text("SELECT id FROM helix_lakes")).scalars().all()
            assert lake_a in visible, "org A cannot see its own lake — policy is too tight"

            # the assertion
            assert lake_b not in visible, (
                "org A can see org B's lake. Row-level security is not in "
                "effect for this connection."
            )

            leaked = c.execute(
                text("SELECT count(*) FROM helix_lakes WHERE id = :b"), {"b": lake_b}
            ).scalar_one()
            assert leaked == 0, (
                "a direct lookup by primary key returned another org's row. "
                "RLS is bypassed, or the policy is missing its USING clause."
            )


def test_cross_org_write_is_refused(
    app_engine: Engine, two_org_lakes, org_a: UUID, org_b: UUID
) -> None:
    """``WITH CHECK`` is the half of the policy people forget.

    ``USING`` governs what you can read; without ``WITH CHECK`` a tenant can
    still *write* a row stamped with someone else's ``org_id`` — which is worse
    than a read leak, because it corrupts the other tenant's data and every
    subsequent read of it looks legitimate.
    """
    with app_engine.connect() as c:
        with c.begin():
            c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})
            with pytest.raises(Exception) as excinfo:
                c.execute(
                    text(
                        """
                        INSERT INTO helix_lakes
                            (id, org_id, workspace_id, key, name, scope_path, status)
                        VALUES (:id, :org, :ws, 'smuggled', 'Smuggled',
                                text2ltree('org_b.ws_b.smuggled'), 'active')
                        """
                    ),
                    {"id": uuid4(), "org": org_b, "ws": WORKSPACE_B},
                )
    msg = str(excinfo.value).lower()
    assert "row-level security" in msg or "violates" in msg, (
        "a tenant wrote a row stamped with another org's org_id; the policy is "
        f"missing its WITH CHECK clause. Error was: {excinfo.value}"
    )


def test_delete_is_revoked_on_retained_tables(app_engine: Engine, org_a: UUID) -> None:
    """Retention is enforced by privilege, not by discipline.

    Concepts and edges are superseded, never deleted. Revoking DELETE is what
    makes the frozen-version guarantee and the ledger's immutability claim
    properties of the database rather than conventions in a repository.
    """
    with app_engine.connect() as c:
        with c.begin():
            c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})
            with pytest.raises(Exception) as excinfo:
                c.execute(text("DELETE FROM helix_concepts WHERE 1=0"))
    assert "permission denied" in str(excinfo.value).lower(), (
        f"helix_app_rw holds DELETE on helix_concepts. Error was: {excinfo.value}"
    )
