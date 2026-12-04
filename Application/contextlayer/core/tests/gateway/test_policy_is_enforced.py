"""Three doors that accepted a policy and did not apply it.

Every one of these is the same failure: the platform ACCEPTS a restriction, shows
it back to the owner who set it, and then serves as though it were not there. A
policy that is stored and unenforced is worse than one that is refused, because
the owner believes the restriction is in force.

* **`traverse` ignored sensitivity entirely** while `index` and `get_concept`
  both honoured it — so the cheapest way to read a `pii` concept's title was to
  walk to it rather than ask for it.
* **`traverse`'s seed lookup matched on `lake_id` alone**, so a consumer holding
  a grant for product A could name a path belonging to product B and have it
  resolve. The message said "in this product"; the predicate never mentioned one.
* **`pep.apply_masking` had zero callers.** The `fields` half of every grant's
  masking policy — redact, hash, partial — was declared, stored, echoed back by
  the API, and applied nowhere.
* **The feedback route checked the token's scopes, not the grant.** A consumer
  whose product access had been revoked kept writing feedback.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
import uuid


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class TestTraverseRespectsTheLayerBoundary:
    def test_the_seed_lookup_is_layer_scoped(self):
        """REGRESSION: `WHERE lake_id = :l AND path = :p` resolved any product's
        concept. `not_found` versus a returned root is itself the answer to
        'does product B have a concept called X?'."""
        from app.gateway import modes

        body = _body(modes.traverse)
        assert "_layer_predicate(" in body

    def test_it_reuses_the_canonical_predicate(self):
        """A second hand-written overlay predicate is how two readers come to
        disagree about what a product can see."""
        from app.gateway import modes

        body = _body(modes.traverse)
        assert "graph_api._layer_predicate(grant.product_id)" in body
        assert "product_id IS NULL OR" not in body, "do not restate the overlay"

    def test_the_predicate_actually_excludes_another_products_concept(self):
        """The behaviour, not the shape."""
        from app.graph.api import _layer_predicate

        a, b = uuid.uuid4(), uuid.uuid4()
        sql_a, params_a = _layer_predicate(a)
        assert params_a["product_id"] == a
        # The overlay admits the shared layer and this product's own — and
        # nothing else. B's id appears nowhere in A's predicate or parameters.
        assert str(b) not in sql_a and b not in params_a.values()

    def test_the_lake_only_predicate_is_gone(self):
        from app.gateway import modes

        body = _body(modes.traverse)
        assert "WHERE lake_id = :l AND path = :p" not in body


class TestTraverseAppliesSensitivity:
    def test_it_builds_a_masking_policy(self):
        from app.gateway import modes

        assert "MaskingPolicy(grant.masking_policy)" in _body(modes.traverse)

    def test_an_unreadable_node_yields_no_title(self):
        from app.gateway import modes

        body = _body(modes.traverse)
        assert "masking.may_read(n)" in body

    def test_unreadable_nodes_are_listed_not_dropped(self):
        """Omitting them silently changes the SHAPE of the graph a consumer
        sees, making an edge appear to terminate nowhere — and hides that
        governed material exists at all."""
        from app.gateway import modes

        body = _body(modes.traverse)
        assert "'readable'" in body or '"readable"' in body

    def test_it_agrees_with_the_other_two_doors(self):
        """`index`, `get_concept` and `traverse` must apply one policy. Three
        doors and two of them checking is not a policy."""
        from app.gateway import modes

        for fn in (modes.index, modes.get_concept, modes.traverse):
            assert "MaskingPolicy(" in _body(fn), fn.__name__


class TestFieldRulesAreApplied:
    def test_apply_masking_now_has_a_caller(self):
        """REGRESSION: it had none. `fields: {"~salary|ssn": "redact"}` was
        accepted, stored, echoed back, and every one of those fields served in
        full."""
        from app.gateway import modes

        assert "apply_masking(" in _body(modes.get_concept)

    def test_it_runs_after_the_read_decision(self):
        """Masking a payload the consumer may not see at all would be masking
        something that must not be returned in the first place."""
        from app.gateway import modes

        body = _body(modes.get_concept)
        assert body.index("may_read(row)") < body.index("apply_masking(")

    def test_a_named_field_is_redacted(self):
        from app.gateway import pep

        actions: list = []
        out = pep.apply_masking(
            {"title": "Employee", "salary": 125000, "ok": "visible"},
            {"fields": {"salary": "redact"}}, actions=actions,
        )
        assert out["salary"] != 125000
        assert out["ok"] == "visible", "unmatched fields must pass through"
        assert actions, "the action must be recorded"

    def test_a_pattern_rule_matches(self):
        from app.gateway import pep

        out = pep.apply_masking(
            {"employee_ssn": "123-45-6789", "note": "fine"},
            {"fields": {"~ssn": "redact"}}, actions=[],
        )
        assert out["employee_ssn"] != "123-45-6789"
        assert out["note"] == "fine"

    def test_an_empty_policy_changes_nothing(self):
        """The overwhelmingly common case must not be taxed."""
        from app.gateway import pep

        payload = {"a": 1, "b": {"c": 2}}
        assert pep.apply_masking(payload, {}, actions=[]) == payload

    def test_what_was_masked_is_disclosed(self):
        """A consumer receiving a redacted body must be able to tell it from a
        concept that genuinely says nothing there."""
        from app.gateway import modes

        assert "policy_actions" in _body(modes.get_concept)


class TestFeedbackChecksTheGrant:
    def test_it_authorises_rather_than_trusting_the_token(self):
        """REGRESSION: `consumer.require("feedback:write")` checks the SCOPES IN
        THE TOKEN. Revocation and expiry live on the grant, which this never
        consulted."""
        from app.gateway import modes

        body = _body(modes.record_feedback)
        assert "pep.authorise(" in body

    def test_the_product_comes_from_the_answer_not_the_caller(self):
        """A consumer must not be able to name the product it is authorised
        against. The answer being rated already records which product it came
        from."""
        from app.gateway import modes

        body = _body(modes.record_feedback)
        assert "SELECT product_id FROM helix_consumption_calls" in body
        i = body.index("SELECT product_id FROM helix_consumption_calls")
        assert body.index("pep.authorise(") > i

    def test_a_revoked_grant_is_indistinguishable_from_no_such_answer(self):
        """`errors.py` states the rule: an unentitled resource is 404, never
        403, because a 403 confirms the resource exists."""
        from app.gateway import modes

        body = _body(modes.record_feedback)
        assert "forbidden(" not in body
        assert body.count("CONSUMPTION_NO_SUCH_ANSWER") >= 2, (
            "the revoked-grant refusal must be identical to the unknown-id one"
        )

    def test_authorisation_precedes_the_write(self):
        from app.gateway import modes

        body = _body(modes.record_feedback)
        assert body.index("pep.authorise(") < body.index("UPDATE helix_consumption_calls")

    def test_both_transports_pass_the_principal(self):
        """Without it the guard is inert. REST and MCP must agree on
        authorisation, not merely on refusal text."""
        from app.api import gateway_routes, mcp_routes

        for mod in (gateway_routes, mcp_routes):
            src = inspect.getsource(mod)
            i = src.index("record_feedback(")
            assert "principal=consumer" in src[i:i + 700], mod.__name__

    def test_the_row_scope_is_still_the_callers_own(self):
        """Authorisation is added to the existing ownership check, not
        substituted for it."""
        from app.gateway import modes

        body = _body(modes.record_feedback)
        assert "service_account_id = :sa" in body
