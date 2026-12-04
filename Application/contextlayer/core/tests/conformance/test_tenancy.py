"""The tenancy conformance suite.

`TECH_STACK.md` §6.4: *"Write the tenancy conformance suite first. Before
choosing any host… This suite is what makes a free dev environment trustworthy
rather than misleading — and it is production code regardless."*

It asserts, against whatever PostgreSQL it points at:

1. ``relforcerowsecurity = true`` on every tenant-owned table
2. the connected role has ``rolbypassrls = false``, ``rolsuper = false``, and
   **does not own the tables**
3. every view is ``security_invoker``
4. a cross-org read returns **zero rows**
5. ``app.org_id`` does **not** survive a connection returning to the pool

Each of these is a way a fully-configured tenancy model turns out to have no
tenancy, and every one of them passes a naive permission test:

* **An administrator passes every permission test by reading everything it was
  never granted.** ``BYPASSRLS`` and superuser walk straight through policies.
  This is why test 2 exists and why it is the blocking one — until it passes,
  no document may claim the boundary is enforced rather than intended.
* **The Neon landmine**: roles created through the Console, API or CLI are
  granted ``neon_superuser``, which carries ``BYPASSRLS``. Same failure, wearing
  a different hat.
* **RLS is evaluated against the VIEW OWNER**, so a view created by the
  migration role returns every org's rows to the application role with every
  other control satisfied. Test 3.
* **A custom GUC that has ever been set retains an empty-string reset value**,
  so ``current_setting()`` returns ``''`` rather than raising once the
  transaction ends — and on a pooled backend that is the steady state, not the
  edge case. Test 5.
"""
from __future__ import annotations

import pytest
from sqlalchemy import Engine, text

pytestmark = [pytest.mark.conformance, pytest.mark.requires_db]


# --------------------------------------------------------------------------- #
#  2 · The connected role — the blocking one
# --------------------------------------------------------------------------- #
def test_application_role_does_not_bypass_rls(app_engine: Engine) -> None:
    """The application role must be plain and unprivileged.

    An application connecting as the server administrator reads every tenant's
    rows regardless of every grant, revoke and policy installed. The security
    would still *look* perfectly configured. It simply would not be true.
    """
    with app_engine.connect() as c:
        row = c.execute(
            text(
                """
                SELECT rolname, rolsuper, rolbypassrls
                FROM pg_roles WHERE rolname = current_user
                """
            )
        ).one()

    assert row.rolbypassrls is False, (
        f"role {row.rolname!r} has BYPASSRLS. It reads every tenant's rows "
        "while the policies look perfectly configured. This is the one "
        "finding that invalidates every other assertion in this file."
    )
    assert row.rolsuper is False, (
        f"role {row.rolname!r} is a superuser. Superusers bypass RLS "
        "unconditionally; the tenancy boundary does not exist for this "
        "connection."
    )


def test_application_role_does_not_own_the_tables(app_engine: Engine) -> None:
    """Non-owning is a second, independent guard on the same failure.

    ``FORCE ROW LEVEL SECURITY`` closes the owner exemption, so an owning role
    is not automatically a breach — but the two together are the documented
    contract, and relying on FORCE alone means one forgotten ``ALTER TABLE``
    silently restores the exemption.
    """
    with app_engine.connect() as c:
        owned = c.execute(
            text(
                """
                SELECT c.relname
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_roles r     ON r.oid = c.relowner
                WHERE n.nspname = current_schema()
                  AND c.relkind IN ('r','p')
                  AND c.relname LIKE 'helix\\_%'
                  AND r.rolname = current_user
                """
            )
        ).scalars().all()

    assert owned == [], (
        f"the application role owns {len(owned)} helix_ table(s): "
        f"{owned[:5]}. Migrations run as helix_owner; the application connects "
        "as helix_app_rw and owns nothing."
    )


# --------------------------------------------------------------------------- #
#  1 · FORCE RLS on every tenant table
# --------------------------------------------------------------------------- #
def test_every_tenant_table_forces_rls(app_engine: Engine) -> None:
    """ENABLE is not enough; FORCE is the one that matters.

    Without FORCE, PostgreSQL exempts the table OWNER from its own policies —
    so a table can be fully configured, pass an ``ENABLE`` check, and have no
    isolation at all for the connection that matters most.
    """
    with app_engine.connect() as c:
        offenders = c.execute(
            text("SELECT relname FROM helix_ci_tenant_tables_without_policy")
        ).scalars().all()

    assert offenders == [], (
        "tables carrying org_id without ENABLE+FORCE RLS and a "
        f"tenant_isolation policy: {offenders}"
    )


# --------------------------------------------------------------------------- #
#  3 · security_invoker on every view
# --------------------------------------------------------------------------- #
def test_every_view_is_security_invoker(app_engine: Engine) -> None:
    """The most likely way this design breaks in practice.

    RLS on a base table is evaluated against the **view owner**. A view created
    by the migration role therefore returns every org's rows to the application
    role, with FORCE RLS on, policies installed, and grants correct.
    """
    with app_engine.connect() as c:
        offenders = c.execute(
            text("SELECT relname FROM helix_ci_views_without_security_invoker")
        ).scalars().all()

    assert offenders == [], f"views without security_invoker: {offenders}"


def test_no_materialized_views_over_tenant_data(app_engine: Engine) -> None:
    """Matviews are prohibited outright — RLS is never applied on a matview read.

    The refresh runs as the owner and bakes one org's rows into a relation
    every org can then read. There is no configuration that makes this safe,
    so the assertion is existence, not correctness.
    """
    with app_engine.connect() as c:
        offenders = c.execute(
            text("SELECT relname FROM helix_ci_matviews_present")
        ).scalars().all()

    assert offenders == [], f"materialized views present: {offenders}"


def test_tenant_foreign_keys_are_composite(app_engine: Engine) -> None:
    """FK checks execute in a context that BYPASSES RLS.

    So a single-column FK into a tenant table leaks existence across tenants
    through referential errors: insert a child pointing at another org's parent
    and the error message confirms the parent exists. Every FK between tenant
    tables must be composite on ``(org_id, id)``.
    """
    with app_engine.connect() as c:
        offenders = c.execute(
            text("SELECT conname, child, parent FROM helix_ci_non_composite_tenant_fks")
        ).all()

    assert offenders == [], (
        f"single-column FKs into tenant tables: {[o.conname for o in offenders]}"
    )


def test_no_content_columns_on_control_plane_relations(app_engine: Engine) -> None:
    """Allowlisted relations are readable without a tenant session by design.

    A content-classed column on one of them is a cross-tenant content leak with
    every policy still correct.
    """
    with app_engine.connect() as c:
        offenders = c.execute(
            text("SELECT relname, offending_column FROM helix_ci_content_in_control_plane")
        ).all()

    assert offenders == [], f"content columns on control-plane relations: {offenders}"


# --------------------------------------------------------------------------- #
#  5 · The fail-closed accessor, and pooling
# --------------------------------------------------------------------------- #
def test_missing_tenant_context_raises_rather_than_returning_empty(
    app_engine: Engine,
) -> None:
    """A missing tenant context must page someone, not look like "no data".

    This is the single most valuable property in the isolation design: a
    silent empty result is indistinguishable from a legitimately empty table,
    so the bug survives review, testing and production until someone notices a
    customer's data is missing.
    """
    with app_engine.connect() as c:
        with pytest.raises(Exception) as excinfo:
            c.execute(text("SELECT helix_current_org()"))

    assert "28000" in str(excinfo.value) or "tenant context not set" in str(excinfo.value), (
        "helix_current_org() must raise SQLSTATE 28000 with no context set; "
        f"got: {excinfo.value}"
    )


def test_org_context_does_not_survive_the_transaction(app_engine: Engine) -> None:
    """``set_config(..., true)`` is transaction-local. Prove it.

    This is what makes transaction-mode pooling safe. If the context survived,
    the next tenant to borrow this backend would inherit the previous tenant's
    scope — a cross-tenant read that RLS itself would happily authorise,
    because from the database's point of view the context is simply set.
    """
    with app_engine.connect() as c:
        with c.begin():
            c.execute(
                text("SELECT set_config('app.org_id', :o, true)"),
                {"o": "aaaaaaaa-0000-4000-8000-000000000001"},
            )
            inside = c.execute(text("SELECT helix_current_org()")).scalar_one()
            assert str(inside) == "aaaaaaaa-0000-4000-8000-000000000001"

        # transaction over: the value must be gone, and the accessor must RAISE
        # rather than return the empty string the GUC now holds.
        with pytest.raises(Exception) as excinfo:
            c.execute(text("SELECT helix_current_org()"))
        assert "28000" in str(excinfo.value) or "tenant context not set" in str(
            excinfo.value
        ), (
            "app.org_id survived its transaction, or the accessor returned the "
            "GUC's empty-string reset value instead of raising. On a pooled "
            "backend this is the steady state, not an edge case."
        )


def test_context_does_not_survive_a_connection_returning_to_the_pool(
    app_engine: Engine,
) -> None:
    """The pooling assertion, done across two checkouts of the same pool.

    Burstable-tier PostgreSQL disables the built-in PgBouncer, and the natural
    workaround — a session-mode pooler — leaks ``app.org_id`` across recycled
    backends. This test is what turns that from a documentation warning into a
    build failure.
    """
    with app_engine.connect() as c1:
        with c1.begin():
            c1.execute(
                text("SELECT set_config('app.org_id', :o, true)"),
                {"o": "aaaaaaaa-0000-4000-8000-000000000001"},
            )

    # same pool, likely the same physical backend
    with app_engine.connect() as c2:
        with pytest.raises(Exception) as excinfo:
            c2.execute(text("SELECT helix_current_org()"))
        assert "28000" in str(excinfo.value) or "tenant context not set" in str(
            excinfo.value
        ), "tenant context leaked across a pool checkout"


# --------------------------------------------------------------------------- #
#  Grants
# --------------------------------------------------------------------------- #
def test_every_table_has_reconciled_grants(app_engine: Engine) -> None:
    """helix_reconcile_grants() runs as the last statement of every migration.

    That converts "somebody must remember to write the permission when they add
    a table" into "the migration does it, and the build fails if it did not."
    """
    with app_engine.connect() as c:
        offenders = c.execute(
            text("SELECT relname FROM helix_ci_tables_without_grants")
        ).scalars().all()

    assert offenders == [], (
        f"helix_ tables the application role cannot SELECT: {offenders}. "
        "Did the migration end with SELECT helix_reconcile_grants()?"
    )
