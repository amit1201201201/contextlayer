"""A machine must be able to reach the surface built for machines.

**The defect these exist for.** Every `/v2` route depended on `get_scoped` ->
`get_principal`, which authenticates a HUMAN session and requires a token shaped
`<org_id>.<token_id>.<secret>`. A consumer token is `hlx_at_<opaque>` with no
dots at all. So a service account could obtain a token from the platform's own
`POST /v2/oauth/token` and then reach **nothing**: every REST primitive, every
MCP tool and the Agent Fabric node returned `identity.no_session`.

It survived because **no test exercised `/v2` over HTTP.** The gateway tests
called the mode functions directly, where the dependency never runs. That is the
shape of gap that lets an entire product surface be dead while its suite is
green, so these tests go through the app, not around it.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest


class TestTheDependencyIsCorrect:
    """Source-level, so they run without a database."""

    def test_v2_routes_do_not_use_the_human_session_dependency(self):
        from app.api import gateway_routes, mcp_routes

        for mod in (gateway_routes, mcp_routes):
            src = inspect.getsource(mod)
            assert "Depends(get_scoped)" not in src, (
                f"{mod.__name__} authenticates consumers with the human-session "
                f"dependency; a machine token has no session and is refused"
            )
            assert "Depends(get_consumer_scoped)" in src

    def test_the_consumer_dependency_refuses_absent_and_unknown_alike(self):
        from app.api import deps

        src = inspect.getsource(deps._org_for_consumer_token)
        assert "consumption.no_credentials" in src
        assert "consumption.invalid_token" in src
        # Revoked and expired must fold into the same refusal as unknown, or the
        # difference in error tells a prober which tokens exist. The lookup is
        # the definer function from 0086, so that is where they are filtered.
        assert "helix_org_for_token" in src
        lookup = next(Path(__file__).resolve().parents[2].glob("alembic/versions/*_0086_*.py")).read_text(
            encoding="utf-8")
        assert "revoked_at IS NULL" in lookup
        assert "expires_at > now()" in lookup

    def test_the_token_endpoint_stays_unauthenticated_by_a_human_session(self):
        """It is the moment BEFORE anyone is authenticated. Requiring a human
        session here would make every headless consumer impossible."""
        from app.api import gateway_routes

        src = inspect.getsource(gateway_routes.issue_token)
        assert "get_consumer_scoped" not in src
        assert "get_scoped" not in src


def _inspect_source(module) -> str:
    import inspect as _i

    return _i.getsource(module)


class TestModeOneWasNeverWired:
    """`synthesize` was a parameter nobody passed.

    Whenever retrieval SUCCEEDED, `ask` fell through every branch and returned
    `answer: None` while `outcome` still said "answer" — so the ledger recorded a
    served answer that did not exist, and Mode 1 had never once run.
    """

    def test_ask_resolves_its_own_synthesiser(self):
        from app.gateway import modes

        src = inspect.getsource(modes.ask)
        assert "_synthesiser(scoped" in src, (
            "resolved in `ask`, not at the call sites — two call sites passing "
            "their own is how the transports drift"
        )

    def test_the_synthesiser_is_given_the_grants_scope(self):
        """Otherwise Mode 1 is wired and still cannot find a model.

        `scope_row` falls back to a ContextVar that middleware sets by matching
        `/lakes/{uuid}` or `/products/{uuid}` in the path. NO consumption path
        has that shape — MCP is `/v2/mcp/{id}/rpc` and the REST ask carries its
        product in the body — so resolution skipped the product and lake tiers,
        fell through to the org slot mapping that the Model Fabric never
        writes, and reported "no answer model bound" over a product that had
        chosen one.

        Asserted on the SIGNATURE and the call, because the string
        `_synthesiser(scoped)` passing was exactly what let this ship.
        """
        import inspect as _inspect

        from app.gateway import modes

        signature = _inspect.signature(modes._synthesiser)
        assert "grant" in signature.parameters, (
            "_synthesiser cannot resolve the product's chosen model without "
            "being told which product"
        )

        body = _inspect.getsource(modes._synthesiser)
        assert "lake_id=grant.lake_id" in body
        assert "product_id=grant.product_id" in body

    def test_every_gateway_model_call_carries_the_scope(self):
        """Three of four call sites passed it and one did not, and the one that
        did not was the headline mode. A rule that holds three times out of four
        is not a rule."""
        import re

        from app.gateway import hybrid, modes

        for module in (hybrid, modes):
            src = _inspect_source(module)
            pattern = "completer" + re.escape("(") + r"\s*(.*?)" + re.escape(")")
            for call in re.finditer(pattern, src, re.S):
                args = call.group(1)
                assert "lake_id=" in args and "product_id=" in args, (
                    f"{module.__name__}: a completer() call omits the scope, so "
                    f"it resolves through a ContextVar no consumption path "
                    f"sets — {' '.join(args.split())[:90]}"
                )

    def test_an_empty_answer_can_never_be_reported_as_an_answer(self):
        from app.gateway import modes

        src = inspect.getsource(modes.ask)
        assert "no_answer" in src

    def test_the_evidence_only_case_is_stated_not_silent(self):
        """A deployment with no answer model is valid and serves Mode 2. What it
        must not do is return an empty string that reads as a product with
        nothing to say."""
        from app.gateway import modes

        src = inspect.getsource(modes.ask)
        assert "evidence_only" in src
        assert "no answer model bound" in src

    def test_the_synthesiser_goes_through_the_model_catalogue(self):
        from app.gateway import modes

        src = inspect.getsource(modes._synthesiser)
        assert "retrieval.answer" in src, "the slot, not a direct provider call"
        assert "completer" in src

    def test_retrieved_material_is_fenced_before_it_reaches_the_model(self):
        """Concept bodies are the customer's accepted meaning, but that meaning
        was often extracted FROM documents — so the same boundary applies."""
        from app.gateway import modes

        src = inspect.getsource(modes._synthesiser)
        assert "untrusted.fence" in src
        assert "untrusted.preamble" in src


class TestReadOnlyAssertion:
    def test_it_exists_where_five_operations_import_it(self):
        """`modes._read_only` imported `READ_ONLY_ASSERTION` from `pep` and
        nothing defined it, so index, search, get_concept, traverse and the
        bundle export all raised ImportError the moment a consumer reached
        them."""
        from app.gateway.pep import READ_ONLY_ASSERTION

        assert READ_ONLY_ASSERTION["read_only"] is True
        assert "never implies authority" in READ_ONLY_ASSERTION["note"]

    def test_index_uses_the_masking_policy_rather_than_a_second_copy(self):
        """`_ORDER` is a TUPLE and index called `.get` on it, so every index
        request raised AttributeError. Written out, it would also have failed
        OPEN — an unregistered sensitivity class defaulted to readable, where
        `may_read` treats an unknown class as the most sensitive."""
        from app.gateway import modes

        src = inspect.getsource(modes.index)
        assert "masking.may_read(" in src
        assert "_ORDER.get" not in src


@pytest.mark.usefixtures("app_engine")
class TestOverHttp:
    """Through the app, not around it — the only kind that would have caught
    this."""

    @pytest.fixture(scope="class")
    def client(self):
        from fastapi.testclient import TestClient

        from app.main import app

        return TestClient(app, raise_server_exceptions=False)

    def test_no_token_is_refused_as_a_consumer_not_as_a_human(self, client):
        r = client.get(
            "/v2/consume/products/00000000-0000-4000-8000-000000000000/index"
        )
        assert r.status_code == 401
        code = r.json()["detail"]["error"]["code"]
        assert code == "consumption.no_credentials", (
            f"got {code}; `identity.no_session` here means the human-session "
            f"dependency is back in front of the machine surface"
        )

    def test_a_forged_token_is_refused_without_saying_why(self, client):
        r = client.get(
            "/v2/consume/products/00000000-0000-4000-8000-000000000000/index",
            headers={"Authorization": "Bearer hlx_at_not_a_real_token"},
        )
        assert r.status_code == 401
        assert r.json()["detail"]["error"]["code"] == "consumption.invalid_token"

    def test_a_non_helix_bearer_is_refused_as_malformed(self, client):
        r = client.get(
            "/v2/consume/products/00000000-0000-4000-8000-000000000000/index",
            headers={"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.fake.sig"},
        )
        assert r.status_code == 401
        assert r.json()["detail"]["error"]["code"] == "consumption.no_credentials"
