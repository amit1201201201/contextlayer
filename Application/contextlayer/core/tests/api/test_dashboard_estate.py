"""The estate an administrator holds, in one read.

`/dashboard` answers "what needs a person right now". This answers the other
question the product is opened with — how big is this, and where is the work —
and it answers it PER PRODUCT, because a product is the unit everything else
belongs to.

Three properties, each of which a previous version of this screen got wrong:

**The unit is the product, not the lake.** The dashboard charted concepts per
lake. A lake is a container; nobody ships one, and a single number for it says
nothing about whether the meaning inside is technical, business or context.

**Three stages, not four.** `draft` and `dev` are one state here — neither is
released and both are somebody still building — so a stage chart with four
columns showed a distinction nobody acts on.

**One read.** Assembled from the per-product endpoints instead, this screen is a
request per product per chart: seventy calls to draw six figures, every one of
which the client then has to keep consistent with the others.
"""

from __future__ import annotations

import inspect

import pytest
from sqlalchemy import text as T


class TestTheUnitIsTheProduct:
    def test_every_product_row_carries_its_own_layer_split(self, scoped_session):
        """Technical, business and context — the three layers the product is
        actually built in, per product. A total alone cannot answer "is this
        product governed, or merely modelled"."""
        from app.api.platform_routes import dashboard_estate

        out = dashboard_estate(scoped=scoped_session)
        assert "products" in out
        for row in out["products"]:
            assert {"technical", "business", "context", "concepts"} <= set(row)
            # The split must ACCOUNT for the total, or one of the four is
            # measuring something else and the chart silently disagrees with
            # the number above it.
            assert row["technical"] + row["business"] + row["context"] == row["concepts"]

    def test_a_products_layers_match_the_database(self, scoped_session):
        """Asserted against the rows, not against the shape. A split that adds
        up and counts the wrong things passes the test above."""
        from app.api.platform_routes import dashboard_estate

        out = dashboard_estate(scoped=scoped_session)
        rows = [p for p in out["products"] if p["concepts"] > 0]
        if not rows:
            pytest.skip("no product in this org holds concepts")

        row = rows[0]
        truth = scoped_session.session.execute(
            T(
                """
                -- CONTEXT FIRST, technical excluding it. Written the other
                -- way round, a `Document` at `context/documents/…` counts in
                -- both and the two layers sum past the total they split — the
                -- bug this test caught, and one this query would reproduce if
                -- it kept the overlapping rule.
                SELECT count(*) FILTER (WHERE k.path LIKE 'context/%')          AS context,
                       count(*) FILTER (WHERE k.path NOT LIKE 'context/%'
                                          AND t.label IN ('Source Table','Document'))
                                                                                AS technical,
                       count(*)                                                 AS concepts
                  FROM helix_concepts k
                  LEFT JOIN helix_node_type_registry t ON t.id = k.node_type_id
                 WHERE k.recorded_to IS NULL AND k.lifecycle <> 'retired'
                   AND k.product_id = :p
                """
            ),
            {"p": row["id"]},
        ).mappings().first()

        assert row["technical"] == truth["technical"]
        assert row["context"] == truth["context"]
        assert row["concepts"] == truth["concepts"]


class TestThreeStagesNotFour:
    def test_no_product_is_reported_as_draft(self, scoped_session):
        """`draft` and `dev` are one state on this screen. Reported separately,
        a stage chart splits "not released" into two columns and invites a
        reader to think one of them means something."""
        from app.api.platform_routes import dashboard_estate

        out = dashboard_estate(scoped=scoped_session)
        stages = {p["stage"] for p in out["products"]}
        assert stages <= {"dev", "uat", "prod"}, stages
        assert "draft" not in stages

    def test_a_product_with_a_prod_version_is_prod(self, scoped_session):
        """Stated over what the payload RETURNS. The endpoint narrows by the
        caller's scope, so a released product in another part of the tree is
        legitimately absent — asserting it must appear tests the fixture's
        org, not the stage rule."""
        from app.api.platform_routes import dashboard_estate

        out = dashboard_estate(scoped=scoped_session)
        released = {
            str(r[0])
            for r in scoped_session.session.execute(
                T("SELECT id FROM helix_context_products"
                  " WHERE current_prod_version_id IS NOT NULL")
            ).all()
        }
        seen = [p for p in out["products"] if p["id"] in released]
        if not seen:
            pytest.skip("no released product inside this caller's scope")
        for row in seen:
            assert row["stage"] == "prod", row["name"]


class TestConsumersAreServiceAccounts:
    def test_the_total_counts_what_the_rows_list(self, scoped_session):
        """`helix_consumers` and `helix_service_accounts` both exist, and only
        the second is what `/consumers` shows. Counting one while listing the
        other is how a tile stops matching the table beneath it."""
        from app.api.platform_routes import dashboard_estate

        out = dashboard_estate(scoped=scoped_session)
        assert out["totals"]["consumers"] == len(out["consumers"])

    def test_a_consumer_reports_the_products_it_may_reach(self, scoped_session):
        """The binding, not the kind. "Three of six are agents" is not a fact
        anybody acts on; which products each one reaches is the row a review
        starts from."""
        from app.api.platform_routes import dashboard_estate

        out = dashboard_estate(scoped=scoped_session)
        for c in out["consumers"]:
            assert isinstance(c["products"], list)
            for granted in c["products"]:
                assert {"id", "name"} <= set(granted)

        # NOTHING IS REPORTED THAT IS NOT GRANTED — the direction that matters
        # on an access screen. The reverse (every live grant appears) cannot be
        # asserted against a raw count here: this database's test role is
        # superuser and bypasses RLS, so an unscoped query sees products the
        # endpoint's own session correctly does not. Over-reporting access is
        # the failure worth a test; under-reporting is visible and safe.
        for cn in out["consumers"]:
            for granted in cn["products"]:
                real = scoped_session.session.execute(
                    T(
                        """
                        SELECT count(*) FROM helix_consumption_grants
                         WHERE service_account_id = :a AND product_id = :p
                           AND revoked_at IS NULL
                        """
                    ),
                    {"a": cn["id"], "p": granted["id"]},
                ).scalar() or 0
                assert real > 0, f"{cn['name']} shown against {granted['name']}"


class TestOneRead:
    def test_the_route_does_not_fan_out(self):
        """A FIXED number of statements, whatever the estate holds — totals,
        products, directories, grants.

        The exact number is the tripwire, not the target: a per-product query
        added inside a loop would be the seventy-request version of this screen
        moved server-side, where it is harder to see. Raising this constant
        should take a moment's thought about which of those it is.
        """
        src = inspect.getsource(
            __import__("app.api.platform_routes", fromlist=["x"]).dashboard_estate
        )
        assert src.count("scoped.session.execute") == 4
        # And none of them inside a loop over the data.
        for line in src.splitlines():
            body = line.strip()
            if body.startswith("for ") and "execute" in body:
                raise AssertionError(f"a query inside a loop: {body}")

    def test_pending_is_the_sum_of_what_it_lists(self, scoped_session):
        """A tile reading 106 must be openable, not merely believed."""
        from app.api.platform_routes import dashboard_estate

        out = dashboard_estate(scoped=scoped_session)
        assert out["totals"]["pending"] == sum(out["pending_breakdown"].values())
