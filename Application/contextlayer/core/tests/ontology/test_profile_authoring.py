"""The Ontology Profile had a reader, a schema, a lifecycle — and no writer.

`helix_ontology_profiles` has existed since migration 0033 with its whole
lifecycle encoded in constraints: `draft → active`, active requires an approval,
one active per layer. `ontology/profile.py` reads it and the engine narrows the
proposable verb list with it.

**Nothing could write it.** A repo-wide search found exactly one production
statement touching the table — a SELECT — with INSERTs only in tests. So the
feature was reachable only by hand-written SQL against production, and the
`profile.manage` capability existed while being spent on two unrelated
pack-import routes.

The tests here are about the properties that make an authoring surface safe
rather than merely present: it cannot activate without approval, it cannot edit
another layer's profile by accident, and it cannot accept a predicate that would
silently narrow the engine to nothing.
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class TestTheWritePathExists:
    def test_the_routes_are_registered(self):
        from app.api import ontology_profile_routes as r

        paths = {
            route.path for route in r.router.routes  # type: ignore[attr-defined]
        }
        assert any(p.endswith("/ontology/profile") for p in paths)
        assert any(p.endswith("/ontology/profile:activate") for p in paths)

    def test_they_are_mounted_on_the_app(self):
        """A router nobody includes is the same defect one level up."""
        import inspect as _i

        from app import main

        assert "ontology_profile_router" in _i.getsource(main)

    def test_they_are_product_scoped(self):
        """The standing rule: every new route is `/products/{id}/…`. A
        lake-shared profile stays readable through the overlay but is authored
        by pack import — a steward working on one product must not change what
        every other product in the lake proposes."""
        from app.api import ontology_profile_routes as r

        for route in r.router.routes:  # type: ignore[attr-defined]
            if "ontology/profile" in route.path:
                assert "/products/{product_id}/" in route.path

    def test_writes_require_the_capability_that_was_named_for_this(self):
        from app.api import ontology_profile_routes as r

        src = inspect.getsource(r)
        assert src.count('requires("profile.manage")') >= 2

    def test_reading_does_not(self):
        """A steward must be able to see what is constraining their build even
        if they cannot change it."""
        from app.api import ontology_profile_routes as r

        assert "requires(" not in _body(r.get_profile)


class TestApprovalCannotBeSkipped:
    def test_the_write_route_only_ever_produces_a_draft(self):
        """A route that could write an active profile directly would make the
        approval optional in the one place it has teeth: the engine reads
        `state='active'` and nothing else."""
        from app.api import ontology_profile_routes as r

        body = _body(r.put_profile)
        assert "'draft'" in body
        assert "'active'" not in body

    def test_state_and_approval_are_not_authorable(self):
        """A caller that could set its own state could activate without
        approval — exactly what the table's CHECK exists to prevent."""
        from app.api.ontology_profile_routes import _AUTHORABLE, ProfileBody

        for forbidden in ("state", "approved_by", "approved_at", "created_by"):
            assert forbidden not in _AUTHORABLE
            assert forbidden not in ProfileBody.model_fields

    def test_activation_records_who_approved_it(self):
        from app.api import ontology_profile_routes as r

        body = _body(r.activate_profile)
        assert "approved_by = :by" in body
        assert "approved_at = now()" in body

    def test_activating_with_no_draft_is_a_stated_refusal(self):
        from app.api import ontology_profile_routes as r

        assert "no draft profile to activate" in inspect.getsource(r.activate_profile)


class TestOneActivePerLayer:
    def test_the_previous_active_is_superseded_first(self):
        """`uq_helix_ontology_profiles_active` is a partial unique index on
        `(org_id, lake_id, product_id) WHERE state = 'active'`. Activating
        without superseding raises a constraint violation instead of a useful
        message."""
        from app.api import ontology_profile_routes as r

        body = _body(r.activate_profile)
        assert body.index("'superseded'") < body.index("state = 'active', approved_by")

    def test_what_was_superseded_is_reported(self):
        from app.api import ontology_profile_routes as r

        assert "superseded" in _body(r.activate_profile)


class TestItEditsThisProductsProfileAndNoOther:
    def test_the_lookup_is_exact_layer_not_overlay(self):
        """`active_profile` deliberately falls back to the lake's profile on
        READ. Using that predicate for a WRITE would let a steward with no
        profile of their own silently edit the lake-shared one."""
        from app.api import ontology_profile_routes as r

        body = _body(r._row)
        assert "product_id = :p" in body
        assert "product_id IS NULL OR" not in body

    def test_the_read_still_shows_what_is_actually_in_force(self):
        """A steward who has authored nothing must see the lake's profile
        constraining their build, not an empty screen implying nothing is."""
        from app.api import ontology_profile_routes as r

        body = _body(r.get_profile)
        assert "active_profile(" in body
        assert "effective" in body

    def test_the_read_says_whose_profile_is_in_force(self):
        """Without this a steward cannot tell 'my product's' from 'the lake's'
        and will edit the wrong one."""
        from app.api import ontology_profile_routes as r

        assert "'source'" in _body(r.get_profile)


class TestPredicatesAreValidated:
    def test_an_unknown_predicate_is_refused(self):
        """`narrow_verbs` INTERSECTS, so a predicate that does not exist
        silently narrows the engine — in the worst case to nothing — and the
        build then reports 'no relationships proposed', which reads as a
        modelling result rather than a typo."""
        from app.api import ontology_profile_routes as r

        body = _body(r.put_profile)
        assert "helix_edge_type_registry" in body
        assert "Unknown predicate" in body

    def test_the_refusal_lists_what_is_available(self):
        from app.api import ontology_profile_routes as r

        assert "'known': sorted(known)" in _body(r.put_profile)

    def test_validation_happens_before_the_write(self):
        from app.api import ontology_profile_routes as r

        body = _body(r.put_profile)
        assert body.index("Unknown predicate") < body.index("INSERT INTO helix_ontology_profiles")


class TestTheShapeMatchesTheReader:
    def test_every_authorable_field_is_hydrated_by_the_reader(self):
        """A field that round-trips through the API and is then ignored by the
        engine is worse than an absent one: the steward believes it applies."""
        from app.api.ontology_profile_routes import _AUTHORABLE
        from app.ontology.profile import OntologyProfile

        fields = set(OntologyProfile.__dataclass_fields__)
        assert set(_AUTHORABLE) <= fields, sorted(set(_AUTHORABLE) - fields)

    def test_the_request_model_matches_the_authorable_set(self):
        from app.api.ontology_profile_routes import _AUTHORABLE, ProfileBody

        assert set(ProfileBody.model_fields) == set(_AUTHORABLE)

    def test_the_associative_policy_vocabulary_matches_the_check(self):
        """The DB CHECK is `auto|manual|off`. A model that accepted anything
        else would turn a typo into a 500."""
        from app.api.ontology_profile_routes import ProfileBody

        pattern = str(ProfileBody.model_fields["associative_policy"].metadata)
        for v in ("auto", "manual", "off"):
            assert v in pattern

    def test_json_columns_are_serialised(self):
        """A python list handed to a jsonb column without `json.dumps` fails at
        the driver, not at validation."""
        from app.api.ontology_profile_routes import _AUTHORABLE, _JSON_FIELDS

        assert _JSON_FIELDS <= set(_AUTHORABLE)
        for scalar in ("domain", "subdomain", "purpose", "scope",
                       "associative_policy", "default_language"):
            assert scalar not in _JSON_FIELDS


class TestItAddsNoInputToTheBuild:
    def test_the_build_still_asks_nothing(self):
        """A product that never opens this surface behaves exactly as before —
        `active_profile` returns None and the engine uses the full registry."""
        from app.graph.ontology_engine import engine

        body = _body(engine.synthesize)
        assert "if onto_profile is not None:" in body

    def test_a_profile_narrows_and_never_widens(self):
        """A profile cannot authorise a predicate the registry does not have."""
        from app.ontology.profile import OntologyProfile

        p = OntologyProfile(id="x", allowed_predicates=["governs", "invented"])
        out = p.narrow_verbs(["governs — a rule governs a thing", "measures — m"])
        assert any("governs" in v for v in out)
        assert not any("invented" in v for v in out)

    def test_an_empty_allow_list_does_not_narrow_at_all(self):
        """The normal case: a profile that says nothing about predicates must
        not silently forbid all of them."""
        from app.ontology.profile import OntologyProfile

        registry = ["governs — x", "measures — y"]
        assert OntologyProfile(id="x").narrow_verbs(registry) == registry
