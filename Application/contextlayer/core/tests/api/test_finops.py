"""Turning token counts into money, without inventing any of it.

Three properties, and each is a way a cost report can be quietly wrong:

**An unpriced model is never free.** Tokens whose model has no rate must be
excluded from the total AND reported, because a total that silently omits them
is too small — and somebody puts a too-small number in a budget.

**A call is costed at the rate in force when it happened.** Prices supersede
rather than overwrite, so entering September's contract must not restate
August's bill.

**Per-consumer figures are an allocation.** Spend is measured against a product;
the runtime does not know which consumer caused a graph induction. The payload
has to say so, because a number presented as metered is a number somebody bills
on.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text as T


@pytest.fixture()
def priced(scoped_session):
    """A model, some calls against it, and a rate — all rolled back after."""
    provider, model = "test-provider", "test-model-a"
    scoped_session.session.execute(
        T("DELETE FROM helix_model_prices WHERE provider = :p"), {"p": provider})
    scoped_session.session.execute(
        T("DELETE FROM helix_model_calls WHERE provider = :p"), {"p": provider})

    lake = scoped_session.session.execute(T("SELECT id FROM helix_lakes LIMIT 1")).scalar()
    if lake is None:
        pytest.skip("no lake in this org")

    # Two calls a week apart, so a dated rate has something to sit between.
    for days, pin, pout in ((10, 1_000_000, 500_000), (2, 2_000_000, 1_000_000)):
        scoped_session.session.execute(
            T(
                """
                INSERT INTO helix_model_calls
                    (org_id, lake_id, slot, model_name, provider,
                     prompt_tokens, completion_tokens, outcome, created_at)
                VALUES (helix_current_org(), :lake, 'test.slot', :model, :provider,
                        :pin, :pout, 'ok', now() - make_interval(days => :d))
                """
            ),
            {"lake": lake, "model": model, "provider": provider,
             "pin": pin, "pout": pout, "d": days},
        )
    return {"provider": provider, "model": model}


class TestAnUnpricedModelIsNeverFree:
    def test_its_tokens_are_reported_outside_the_total(self, scoped_session, priced):
        from app.api.finops_routes import finops_summary

        out = finops_summary(scoped=scoped_session)
        assert out["totals"]["unpriced_calls"] >= 2
        assert out["totals"]["unpriced_tokens"] >= 4_500_000

    def test_the_model_is_listed_as_unpriced_with_its_tokens_intact(
        self, scoped_session, priced
    ):
        """Listing only priced models would hide exactly the row somebody opens
        this page to act on."""
        from app.api.finops_routes import list_prices

        row = next(
            m for m in list_prices(scoped=scoped_session)["models"]
            if m["model_name"] == priced["model"]
        )
        assert row["priced"] is False
        assert row["input_per_million"] is None
        assert row["input_tokens"] == 3_000_000


class TestTheRateInForceWhenTheCallHappened:
    def test_a_first_rate_reaches_back_to_the_first_call(self, scoped_session, priced):
        """Defaulting to `now()` is correct and useless: every call already made
        is older than the price, so a freshly-priced estate reports zero across
        all of its history."""
        from app.api.finops_routes import PriceBody, finops_summary, set_price

        set_price(
            body=PriceBody(provider=priced["provider"], model_name=priced["model"],
                           model_type="llm", input_per_million=1.0,
                           output_per_million=10.0),
            principal=scoped_session.principal, scoped=scoped_session,
        )
        out = finops_summary(scoped=scoped_session)
        # 3M input at $1/M + 1.5M output at $10/M = 3 + 15 = 18
        assert out["totals"]["unpriced_calls"] == 0
        by_model = next(m for m in out["by_model"] if m["model_name"] == priced["model"])
        assert by_model["cost"] == pytest.approx(18.0, abs=0.01)

    def test_a_later_rate_does_not_restate_earlier_calls(self, scoped_session, priced):
        """THE PROPERTY THE WHOLE DATED TABLE EXISTS FOR. Changing a rate must
        not rewrite a bill that has already been rendered."""
        from app.api.finops_routes import PriceBody, finops_summary, set_price

        set_price(
            body=PriceBody(provider=priced["provider"], model_name=priced["model"],
                           model_type="llm", input_per_million=1.0,
                           output_per_million=10.0),
            principal=scoped_session.principal, scoped=scoped_session,
        )
        before = next(
            m for m in finops_summary(scoped=scoped_session)["by_model"]
            if m["model_name"] == priced["model"]
        )["cost"]

        # A second, much dearer rate. It starts NOW, so both calls — which are
        # in the past — keep the rate they were charged at.
        set_price(
            body=PriceBody(provider=priced["provider"], model_name=priced["model"],
                           model_type="llm", input_per_million=99.0,
                           output_per_million=990.0),
            principal=scoped_session.principal, scoped=scoped_session,
        )
        after = next(
            m for m in finops_summary(scoped=scoped_session)["by_model"]
            if m["model_name"] == priced["model"]
        )["cost"]
        assert after == pytest.approx(before, abs=0.01), (
            "a new rate restated calls it was never in force for")

    def test_an_embedding_model_takes_no_output_rate(self, scoped_session, priced):
        """It produces no completion. Storing zero would claim output is free
        rather than that there is none."""
        from app.api.finops_routes import PriceBody, list_prices, set_price

        set_price(
            body=PriceBody(provider=priced["provider"], model_name=priced["model"],
                           model_type="embedding", input_per_million=0.02,
                           output_per_million=5.0),
            principal=scoped_session.principal, scoped=scoped_session,
        )
        row = next(
            m for m in list_prices(scoped=scoped_session)["models"]
            if m["model_name"] == priced["model"]
        )
        assert row["output_per_million"] is None


class TestAllocationSaysSoOutLoud:
    def test_the_payload_declares_its_basis(self, scoped_session):
        """A per-consumer figure that does not say it is apportioned is a figure
        somebody will bill on."""
        from app.api.finops_routes import finops_by_consumer

        out = finops_by_consumer(scoped=scoped_session)
        assert "basis" in out
        assert "alloc" in out["basis"].lower()

    def test_every_share_is_a_fraction_of_its_product(self, scoped_session):
        from app.api.finops_routes import finops_by_consumer

        out = finops_by_consumer(scoped=scoped_session)
        by_product: dict[str, float] = {}
        for r in out["rows"]:
            assert 0 <= r["share"] <= 1, r
            by_product[r["product_id"]] = by_product.get(r["product_id"], 0) + r["share"]
        for product, total in by_product.items():
            assert total == pytest.approx(1.0, abs=0.01), (
                f"shares for {product} sum to {total}, not 1")
