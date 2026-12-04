"""Two customer vocabularies that were read from a profile nobody passed.

The same defect twice, in two modules, each with a comment asserting the feature
worked:

* `semantic/normalize.py` — `_lexicon(profile)` reads
  `naming_conventions["money_tokens"]` and `["money_qualifiers"]`, and
  `classify()` takes a `profile=` argument. The one production call site passed
  none, so `profile` was always `None` and the shipped ENGLISH defaults were the
  only vocabulary that ever applied. A tenant whose ledger says `bedrag` or
  `montant` had every money column classified as an ordinary number.

* `graph/inference.py` — `_opposing_pairs(profile)` reads
  `naming_conventions["opposing_terms"]`, and its comment states outright that
  the value *is* read from `helix_ontology_profiles`. It was not, on any live
  path.

Both are the shape this codebase keeps producing: a parameter threaded most of
the way, and a comment describing the finished state.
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


def _profile(**naming):
    from app.ontology.profile import OntologyProfile

    return OntologyProfile(id="test", naming_conventions=naming)


class TestTheMoneyVocabularyReachesTheClassifier:
    def test_a_non_english_money_column_is_missed_without_a_profile(self):
        """The status quo this documents — not a defect in `classify`, which is
        doing exactly what it was told."""
        from app.semantic.normalize import classify

        assert classify("bedrag", "numeric", sibling_names=["order_id"]).dimension != "money"

    def test_the_customers_own_token_is_honoured(self):
        from app.semantic.normalize import classify

        d = classify("bedrag", "numeric", sibling_names=["order_id"],
                     profile=_profile(money_tokens=["bedrag", "montant"]))
        assert d.dimension == "money"

    def test_the_build_now_passes_the_profile(self):
        """REGRESSION: the single call site omitted it."""
        from app.semantic import normalize

        body = _body(normalize.declare)
        assert "active_profile(" in body
        assert "profile=onto_profile" in body

    def test_it_loads_the_ontology_profile_not_the_estate_profile(self):
        """Two objects share the word `profile` in this function and nothing
        else — which is exactly how the wiring came to be missed. `profile_mod`
        is tables and columns; `active_profile` is the steward-authored row."""
        from app.semantic import normalize

        body = _body(normalize.declare)
        assert "from ..ontology import active_profile" in body
        assert "profile_mod.build(" in body

    def test_the_profile_is_loaded_once_not_per_column(self):
        """A per-column query would run this on every column of every table."""
        from app.semantic import normalize

        body = _body(normalize.declare)
        assert body.count("active_profile(") == 1

    def test_the_english_defaults_still_apply_when_no_profile_exists(self):
        """The overwhelmingly common case must not regress."""
        from app.semantic.normalize import classify

        assert classify("amount", "numeric", sibling_names=["currency"]).dimension == "money"


class TestOpposingTermsReachContradictionDetection:
    def test_the_builtin_list_does_not_know_a_customers_terms(self):
        from app.graph.inference import _incompatible

        assert _incompatible("computed on netto", "computed on bruto") is None

    def test_a_declared_pair_is_detected(self):
        from app.graph.inference import _incompatible

        out = _incompatible(
            "settlement is computed on netto",
            "settlement is computed on bruto",
            profile=_profile(opposing_terms=[
                {"left": ["netto"], "right": ["bruto"], "label": "which base"}
            ]),
        )
        assert out == "which base"

    def test_detect_contradictions_loads_the_profile(self):
        """REGRESSION: the comment asserted the value was read from
        `helix_ontology_profiles`; the only call site passed nothing."""
        from app.graph import inference

        body = _body(inference.detect_contradictions)
        assert "active_profile(" in body
        assert "profile=onto_profile" in body

    def test_a_declared_set_replaces_the_builtins(self):
        """A customer who has stated their vocabulary should not also inherit
        somebody else's."""
        from app.graph.inference import _opposing_pairs

        pairs = _opposing_pairs(_profile(opposing_terms=[
            {"left": ["a"], "right": ["b"], "label": "x"}
        ]))
        assert len(pairs) == 1
        assert pairs[0][2] == "x"

    def test_no_declaration_falls_back_to_the_builtins(self):
        from app.graph.inference import _BUILTIN_OPPOSING, _opposing_pairs

        assert _opposing_pairs(None) == _BUILTIN_OPPOSING
        assert _opposing_pairs(_profile()) == _BUILTIN_OPPOSING


class TestAMalformedProfileDegradesRatherThanCrashing:
    def test_a_wrongly_shaped_entry_is_skipped(self):
        """This called `d.get(...)` on whatever the list held. Safe while the
        only writer was a pack import; unsafe the moment a steward could author
        the field through the API, where `[["net", "gross"]]` is an obvious and
        wrong first guess at the shape.

        The symptom would not be a validation error — it is an AttributeError
        inside a background inference pass, so contradictions would quietly stop
        being found."""
        from app.graph.inference import _incompatible

        out = _incompatible(
            "computed on netto", "computed on bruto",
            profile=_profile(opposing_terms=[["netto", "bruto"]]),
        )
        assert out is None  # degraded to the built-ins, did not raise

    def test_a_partially_malformed_list_keeps_its_valid_entries(self):
        from app.graph.inference import _opposing_pairs

        pairs = _opposing_pairs(_profile(opposing_terms=[
            "nonsense",
            {"left": ["a"], "right": ["b"], "label": "good"},
        ]))
        assert len(pairs) == 1
        assert pairs[0][2] == "good"

    def test_an_entry_missing_a_side_is_skipped(self):
        """A pair with only a left side compares against nothing."""
        from app.graph.inference import _BUILTIN_OPPOSING, _opposing_pairs

        assert _opposing_pairs(_profile(opposing_terms=[{"left": ["a"]}])) == _BUILTIN_OPPOSING


class TestFieldsThatWereStoredAndReadByNothing:
    """Six fields were hydrated in `active_profile` and referenced nowhere else
    in `app/`. That was survivable while the table had no writer; it became a
    real honesty problem the moment a steward could author them through an API,
    because then believing they applied was reasonable."""

    def _p(self, **kw):
        from app.ontology.profile import OntologyProfile

        return OntologyProfile(id="t", **kw)

    def test_a_non_english_default_language_instructs_the_model(self):
        p = self._p(default_language="nl")
        assert "nl" in p.as_prompt()

    def test_english_adds_no_instruction(self):
        """A line telling the model to write in English is noise in every
        prompt it appears in."""
        assert self._p(default_language="en").as_prompt() == ""

    def test_locales_reach_the_prompt(self):
        assert "nl-NL" in self._p(locales=["nl-NL"]).as_prompt()

    def test_an_identity_rule_becomes_an_instruction(self):
        out = self._p(identity_rules=[
            {"entity": "Partner", "identified_by": ["partner_id", "city"]}
        ]).as_prompt()
        assert "Partner" in out and "partner_id" in out

    def test_a_free_text_identity_rule_also_works(self):
        """A steward will type a sentence before they learn the object shape."""
        assert "same person" in self._p(
            identity_rules=["two rows with one email are the same person"]
        ).as_prompt()

    def test_privacy_never_propose_reaches_the_model(self):
        out = self._p(privacy_policy={"never_propose": ["customer_phone"]}).as_prompt()
        assert "customer_phone" in out and "Do NOT propose" in out

    def test_an_empty_profile_still_produces_nothing(self):
        """The normal case. A product that never opened the screen must send
        exactly the prompt it always did."""
        assert self._p().as_prompt() == ""

    def test_stakeholders_is_documentation_and_says_so(self):
        """It reaches no decision. Rather than pretend otherwise, the API
        declares it — a field that is recorded and inert must SAY it is."""
        import inspect

        from app.api import ontology_profile_routes as r

        src = inspect.getsource(r.get_profile)
        assert "documentation_only" in src
        assert "stakeholders" in src

    def test_the_api_separates_enforced_from_advisory(self):
        """`allowed_predicates` is intersected deterministically;
        `intended_decisions` is instruction text a model may ignore. Presenting
        them as one thing would overstate the weaker half."""
        import inspect

        from app.api import ontology_profile_routes as r

        src = inspect.getsource(r.get_profile)
        assert "constrains_the_build" in src
        assert "instructs_the_model" in src


class TestTheProfileReachesEverySchemaPass:
    def test_all_three_schema_passes_accept_it(self):
        import inspect

        from app.graph.ontology_engine import passes

        for fn in (passes.propose_entities, passes.propose_relationships,
                   passes.propose_metrics):
            assert "onto_profile" in inspect.signature(fn).parameters, fn.__name__

    def test_the_engine_passes_it_to_all_of_them(self):
        import inspect

        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        assert src.count("onto_profile=onto_profile") >= 3

    def test_the_prompts_carry_a_slot_for_it(self):
        import inspect

        from app.graph.ontology_engine import passes

        src = inspect.getsource(passes)
        assert src.count("{profile}") >= 3

    def test_no_profile_means_no_prompt_change(self):
        from app.graph.ontology_engine.passes import _profile_block

        assert _profile_block(None) == ""


class TestAssociativePolicyGovernsTheDetector:
    def test_the_detector_is_finally_called(self):
        """`app/ontology/associative.py` was complete, domain-neutral and had
        ZERO callers, while `associative_policy` was the field that should have
        driven it and was read by nothing. Two dead things meant to be one live
        one."""
        import inspect

        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        assert "associative.detect(" in src

    def test_off_skips_detection(self):
        import inspect

        from app.graph.ontology_engine import engine

        assert "assoc_policy != 'off'" in inspect.getsource(engine.synthesize).replace('"', "'")

    def test_it_defaults_to_auto_when_no_profile_exists(self):
        import inspect

        from app.graph.ontology_engine import engine

        assert '"auto"' in inspect.getsource(engine.synthesize)

    def test_the_detection_is_only_ever_a_prior(self):
        """The model may still decide a candidate is a plain join — it can read
        the column names and the heuristic cannot. Overriding that would be a
        structural guess outranking the evidence."""
        import inspect

        from app.ontology import associative

        assert "never as an instruction" in inspect.getsource(associative.as_prompt)

    def test_it_finds_a_real_associative_class(self):
        """A table linking two others AND carrying its own attributes."""
        from app.graph.ontology_engine.profile import Column, Table
        from app.ontology import associative

        t = Table(
            id="1", source="s", name="order_items",
            columns=[Column(name="order_id", type="bigint"),
                     Column(name="menu_item_id", type="bigint"),
                     Column(name="quantity", type="integer"),
                     Column(name="valid_from", type="timestamptz")],
        )
        assert associative.detect([t]), "a linking table with attributes is associative"
