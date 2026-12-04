"""The verb registry must not grow into the thing it exists to prevent.

`predicates.py` argues, correctly, that no platform can ship a business verb
list: `reports_to` is meaningless in a supply chain, `supplied_by` is
meaningless in a workforce, and the union of every domain's verbs is the
200-type registry the type system exists to prevent. So verbs are proposed from
the estate.

Two holes let that design produce the outcome it was written to avoid.

* **Nothing compared two verbs by anything but exact string equality.** The
  reference org accumulated `located_in`, `located_at` AND `is_located_in` as
  three sanctioned types for one relationship, plus `paid_to`/`is_paid_to`, and
  six inverse pairs written as two forward edges. 25 relationships expressed
  roughly 13 facts.
* **The verb list handed to the model was org-wide**, with no product, lake or
  builtin filter — and every domain verb is registered `Entity -> Entity`, so
  the direction filter screened none of them out. An invoicing product would
  have been offered `has_absence_record` and `payslip_for` as sanctioned
  vocabulary, and the registry is append-only.
"""
from __future__ import annotations

import importlib

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph

predicates = importlib.import_module("app.graph.ontology_engine.predicates")
verify_mod = importlib.import_module("app.graph.ontology_engine.verify")
engine = importlib.import_module("app.graph.ontology_engine.engine")


class TestOrthographicVariantsFold:
    @pytest.mark.parametrize(
        "a,b",
        [
            ("located_in", "is_located_in"),
            ("located_in", "located_at"),
            ("paid_to", "is_paid_to"),
            ("assigned_to", "is_assigned_to"),
        ],
    )
    def test_one_verb_spelled_two_ways_shares_a_stem(self, a, b):
        assert predicates.verb_stem(a) == predicates.verb_stem(b)

    @pytest.mark.parametrize(
        "a,b",
        [
            ("governs", "government"),   # the over-stemming a real stemmer fails
            ("assigned_to", "employs"),  # an inverse pair, not a spelling
            ("reviews", "reviewed_by"),
            ("measures", "manages"),
        ],
    )
    def test_genuinely_different_verbs_do_not_fold(self, a, b):
        """The limit that keeps this safe. This key gates whether a verb may
        exist, so folding two real verbs is worse than missing a duplicate."""
        assert predicates.verb_stem(a) != predicates.verb_stem(b)

    def test_a_gap_whose_stem_already_exists_is_refused_by_name(self):
        """And names the verb to use. A reviewer told only "duplicate" has to go
        and find which one."""
        proposals, rejected = predicates.shape(
            [{"wanted_verb": "is_located_in", "from": "Department", "to": "Location"}],
            existing_verbs={"located_in"},
            known_entities={"Department", "Location"},
        )
        assert not proposals, "the duplicate spelling was accepted"
        why = " ".join(w for _, w in rejected)
        assert "located_in" in why, f"the existing verb was not named: {why}"


class TestOneFactIsOneEdge:
    def _rel(self, frm, verb, to):
        return {"from": frm, "verb": verb, "to": to,
                "evidence": "domain", "why": "test"}

    def test_a_synonym_restatement_is_collapsed(self, monkeypatch):
        """`located_in` and `is_located_in` between the same pair are one fact.
        The dedupe key used the raw verb, so both survived into the pack."""
        prof = _profile_with(["departments", "locations"])
        v = verify_mod.verify(
            prof,
            entities=[{"name": "Department", "grounded_in": ["db.departments.id"]},
                      {"name": "Location", "grounded_in": ["db.locations.id"]}],
            relationships=[
                self._rel("Department", "located_in", "Location"),
                self._rel("Department", "is_located_in", "Location"),
            ],
            allowed_verbs={"located_in", "is_located_in"},
        )
        assert len(v.relationships) == 1, [r["verb"] for r in v.relationships]

    def test_an_inverse_restatement_is_collapsed_when_the_registry_agrees(self):
        """`Payslip Line part_of Payslip` and `Payslip contains_line Payslip
        Line` are one relationship read from two ends."""
        prof = _profile_with(["payslips", "payslip_lines"])
        v = verify_mod.verify(
            prof,
            entities=[{"name": "Payslip", "grounded_in": ["db.payslips.id"]},
                      {"name": "Payslip Line", "grounded_in": ["db.payslip_lines.id"]}],
            relationships=[
                self._rel("Payslip Line", "part_of", "Payslip"),
                self._rel("Payslip", "contains_line", "Payslip Line"),
            ],
            allowed_verbs={"part_of", "contains_line"},
            inverses={"contains_line": "part of"},
        )
        assert len(v.relationships) == 1, [r["verb"] for r in v.relationships]

    def test_a_reversal_the_registry_does_not_call_an_inverse_survives(self):
        """The restraint. A different verb running the other way between the
        same two things is a second fact, not a duplicate."""
        prof = _profile_with(["employees", "departments"])
        v = verify_mod.verify(
            prof,
            entities=[{"name": "Employee", "grounded_in": ["db.employees.id"]},
                      {"name": "Department", "grounded_in": ["db.departments.id"]}],
            relationships=[
                self._rel("Employee", "assigned_to", "Department"),
                self._rel("Department", "budgeted_by", "Employee"),
            ],
            allowed_verbs={"assigned_to", "budgeted_by"},
            inverses={},
        )
        assert len(v.relationships) == 2


class TestTheVerbListIsScoped:
    def test_the_registry_read_is_not_org_wide(self):
        """An invoicing product must not be handed a workforce vocabulary. The
        read had no product, lake or builtin filter, and every domain verb is
        registered Entity -> Entity so nothing screened on direction either."""
        import inspect

        src = inspect.getsource(engine._allowed_verbs)
        assert "lake_id" in src, "the verb list is no longer scoped to a lake"
        assert "et.builtin" in src, (
            "builtins must stay in scope — they are the platform's own "
            "vocabulary and carry no domain"
        )

    def test_a_lake_with_no_edges_gets_only_the_platform_vocabulary(self, scoped_session):
        """The property, stated so it cannot skip.

        A brand-new estate — an invoicing lake on day one — must be offered the
        builtins and NOTHING another product minted. Asserting this against a
        lake id that owns no edges needs no fixture data and no pre-existing
        domain verbs, so it runs everywhere rather than skipping on the org that
        happens to be first out of `helix_lakes`.
        """
        import uuid as _uuid

        # A DOMAIN VERB THAT BELONGS TO SOMEBODY ELSE, written here rather than
        # assumed. The first version of this test asserted no domain verb leaked
        # into a fresh lake and passed with the fix REMOVED, because the org it
        # runs in happens to hold no domain verbs at all — a test that cannot
        # fail is not a guard, it is a green tick.
        planted = f"leak_probe_{_uuid.uuid4().hex[:8]}"
        scoped_session.session.execute(
            T("INSERT INTO helix_edge_type_registry "
              "  (id, org_id, key, family, label, description, builtin, "
              "   allowed_source_types, allowed_target_types) "
              # TWO PARAMETERS, not one bound twice: `key` is citext and
              # `label` is text, and one parameter in both positions makes
              # PostgreSQL deduce two types and refuse the statement. The
              # conformance suite has a rule for exactly this; writing the
              # fixture is where you find out it applies to tests too.
              "VALUES (:id, :o, :k, 'domain', :lbl, 'planted by a test', false, "
              "        CAST('[\"Entity\"]' AS jsonb), CAST('[\"Entity\"]' AS jsonb))"),
            {"id": _uuid.uuid4(), "o": scoped_session.org_id,
             "k": planted, "lbl": planted},
        )

        fresh, _ = engine._allowed_verbs(scoped_session, lake_id=_uuid.uuid4())
        keys = {v.split(" — ")[0] for v in fresh}

        assert keys, "scoping removed the builtins too"
        assert planted not in keys, (
            "a lake with no edges was handed a domain verb minted elsewhere — "
            "this is how an invoicing product ends up offered `has_absence_record`"
        )


def _profile_with(tables):
    """A REAL `EstateProfile`, not a hand-rolled double.

    The first version of this was a stub with the two methods `verify` appeared
    to need; it then needed `has_column`, then `table`, and each miss surfaced as
    an AttributeError rather than as a failed assertion. A double that has to
    grow a method every time the code under test is read properly is not
    isolating the test from the database — it is re-implementing the profile,
    badly, in the test file.
    """
    import uuid as _uuid

    from app.graph.ontology_engine.profile import Column, EstateProfile, Table

    return EstateProfile(
        lake_id=_uuid.uuid4(),
        product_id=None,
        tables=[
            Table(id=None, name=name, source="db",
                  columns=[Column(name="id", type="uuid")])
            for name in tables
        ],
        modelled=[],
    )
