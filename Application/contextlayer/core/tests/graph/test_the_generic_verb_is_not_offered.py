"""`relates_to` is sanctioned, and must never be offered to the model.

Its registry description says "a domain relationship between two entity types…
the specific verb is carried as a property on the edge". Nothing carries it. So
the edge asserts only that two things are connected, which is the one thing a
graph already tells you by drawing a line.

The platform said two contradictory things about it:

  · `predicates._VACUOUS` REFUSES it when the model proposes it;
  · `_allowed_verbs` OFFERED it as sanctioned vocabulary.

On an established lake that contradiction was survivable. On a NEW one it was
not, because verb scoping means builtins are all a fresh estate can see — so the
one verb that fits everything was the only one that fit anything. Measured on a
fresh product: 8 of 10 entity-to-entity edges were `relates_to`, ONE predicate
was proposed all run, and 18 of 28 entities finished with no relationship at
all. The prompt spends a paragraph forbidding vague fallbacks while the verb
list handed one over.
"""
from __future__ import annotations

import importlib

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph


def _keys(offered: list[str]) -> set[str]:
    """The verb KEYS out of what `_allowed_verbs` returns.

    It returns "key — description", not a bare key, so a plain
    `"relates_to" not in verbs` can never be false however broken the filter is.
    The first draft of this file asserted exactly that and passed with the fix
    deliberately removed — a test that cannot fail, guarding a fix that had
    only ever been checked by eye.
    """
    return {s.split(" — ")[0].strip() for s in offered}

engine = importlib.import_module("app.graph.ontology_engine.engine")
predicates = importlib.import_module("app.graph.ontology_engine.predicates")
registry_seed = importlib.import_module("app.graph.registry_seed")


def test_it_is_registered_and_still_usable(scoped_session):
    """Withheld from the PROMPT, not retired. Edges that already use it stay
    valid and readable — an edge type in this platform cannot be retired, and
    rewriting history to tidy a vocabulary is not on the table."""
    registry_seed.ensure_registry(scoped_session)
    row = scoped_session.session.execute(
        T("SELECT builtin, approval_state FROM helix_edge_type_registry"
          " WHERE org_id = helix_current_org() AND key = 'relates_to'"),
    ).first()
    assert row is not None, "the verb was deleted rather than withheld"
    assert row.builtin and row.approval_state == "approved"


def test_it_is_not_offered_to_the_model(scoped_session):
    """The fix itself."""
    registry_seed.ensure_registry(scoped_session)
    verbs = _keys(engine._allowed_verbs(scoped_session)[0])
    assert verbs, "the offered list is empty — this test would pass vacuously"
    # The guard against the first draft's mistake: the parse must be working.
    assert "part_of" in verbs, f"the key parse is broken, so nothing below means anything: {verbs}"
    assert "relates_to" not in verbs, (
        "the model is being handed the generic verb again; it will answer every "
        "question with it and propose almost nothing"
    )


def test_a_fresh_lake_still_has_a_real_vocabulary(scoped_session):
    """The negative half. Withholding one verb must not leave a new estate with
    nothing to say — if it did, the honest fix would be seeding more builtins,
    not putting the vacuous one back."""
    registry_seed.ensure_registry(scoped_session)
    import uuid

    verbs = _keys(engine._allowed_verbs(scoped_session, lake_id=uuid.uuid4())[0])
    assert len(verbs) >= 8, f"a new lake sees only {len(verbs)} verbs: {sorted(verbs)}"


def test_both_directions_agree(scoped_session):
    """The contradiction that caused this, asserted as one property: a verb the
    proposer refuses must not be a verb the offerer recommends."""
    registry_seed.ensure_registry(scoped_session)
    offered = _keys(engine._allowed_verbs(scoped_session)[0])
    refused = {str(v).strip().lower() for v in predicates._VACUOUS}
    assert not (offered & refused), (
        f"offered as sanctioned and refused when proposed: {sorted(offered & refused)}"
    )
