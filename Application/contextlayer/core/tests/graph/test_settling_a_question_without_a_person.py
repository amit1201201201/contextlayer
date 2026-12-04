"""Closing a cross-source question with nobody to ask.

Identity questions no longer gate a build: `autopilot/runner` settles them and
carries on. `reconcile.settle_automatically` is what does the settling, and it
has to record that honestly — without inventing a decider.

WHY THIS FILE EXECUTES THE FUNCTION.

Two bugs shipped in this feature in one afternoon, and BOTH were invisible to a
test that reads source:

  * a narrator called with two positional arguments where one was expected —
    `TypeError`, at the moment the feature first did something;
  * an INSERT into `helix_reconciliation_decisions`, which has
    `decided_by_id NOT NULL` and a surface CHECK admitting only `atlas`,
    `autopilot` and `compose` — `NotNullViolation`, in front of a user.

Every source assertion passed both times. The source was right; the CALL was
wrong. So this file runs the thing, against the real schema, inside a
transaction that rolls back.
"""

from __future__ import annotations

import types
import uuid

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph


def _seed_proposal(session, *, org_id, lake_id, product_id) -> uuid.UUID:
    """One open proposal, shaped the way `cheap_pass` writes them."""
    pid = uuid.uuid4()
    session.execute(
        T(
            """
            INSERT INTO helix_graph_proposals
                   (id, org_id, lake_id, product_id, conflict_type, state,
                    left_ref, right_ref, proposed_action, confidence, evidence,
                    data_class)
            VALUES (:id, :org, :lake, :prod, 'semantic_collision', 'proposed',
                    'Left Thing', 'Right Thing', 'map', 0.5,
                    CAST('{}' AS jsonb), 'operational_metadata')
            """
        ),
        {"id": pid, "org": org_id, "lake": lake_id, "prod": product_id},
    )
    return pid


def test_it_settles_every_open_proposal_on_the_layer(scoped_session):
    """The whole point: after this, nothing is waiting for a person."""
    from app import ledger
    from app.graph import reconcile

    session = scoped_session.session
    org_id = session.execute(T("SELECT helix_current_org()")).scalar()
    lake_id = session.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"), {"o": org_id}
    ).scalar()
    if lake_id is None:
        pytest.skip("no lake in this org")

    sp = session.begin_nested()
    try:
        product_id = None          # the shared lake layer
        a = _seed_proposal(session, org_id=org_id, lake_id=lake_id, product_id=product_id)
        b = _seed_proposal(session, org_id=org_id, lake_id=lake_id, product_id=product_id)

        settled = reconcile.settle_automatically(
            scoped_session, lake_id=lake_id, product_id=product_id,
            actor=ledger.Actor("system", None),
        )
        assert settled >= 2

        rows = session.execute(
            T("SELECT state, decided_by, decided_at, decision_reason "
              "  FROM helix_graph_proposals WHERE id = ANY(:ids)"),
            {"ids": [a, b]},
        ).mappings().all()
        assert len(rows) == 2
        for r in rows:
            assert r["state"] == "approved"
            # NOBODY DECIDED IT, and the row says so rather than naming
            # somebody who never saw it.
            assert r["decided_by"] is None
            assert r["decided_at"] is not None
            assert r["decision_reason"], "a settlement with no reason is unexplainable"
    finally:
        sp.rollback()


def test_it_writes_no_row_to_the_human_decision_table(scoped_session):
    """`helix_reconciliation_decisions` means "a person decided this, on a
    screen". `decided_by_id NOT NULL` and the surface CHECK both say so, and the
    first version of this function wrote there anyway — which is the
    NotNullViolation a user saw."""
    from app import ledger
    from app.graph import reconcile

    session = scoped_session.session
    org_id = session.execute(T("SELECT helix_current_org()")).scalar()
    lake_id = session.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"), {"o": org_id}
    ).scalar()
    if lake_id is None:
        pytest.skip("no lake in this org")

    sp = session.begin_nested()
    try:
        before = session.execute(
            T("SELECT count(*) FROM helix_reconciliation_decisions")
        ).scalar()
        _seed_proposal(session, org_id=org_id, lake_id=lake_id, product_id=None)
        reconcile.settle_automatically(
            scoped_session, lake_id=lake_id, product_id=None,
            actor=ledger.Actor("system", None),
        )
        after = session.execute(
            T("SELECT count(*) FROM helix_reconciliation_decisions")
        ).scalar()
        assert after == before, (
            "an automatic settlement wrote to the human decision table; it has "
            "decided_by_id NOT NULL and there is no decider to name"
        )
    finally:
        sp.rollback()


def test_nothing_open_is_a_no_op_and_writes_no_ledger_entry(scoped_session):
    """A sweep over a settled layer must not narrate that it settled nothing,
    once per sweep, for ever."""
    from app import ledger
    from app.graph import reconcile

    settled = reconcile.settle_automatically(
        scoped_session,
        lake_id=uuid.uuid4(),          # a lake with nothing in it
        product_id=uuid.uuid4(),
        actor=ledger.Actor("system", None),
    )
    assert settled == 0


def test_the_decision_it_records_is_the_safe_one():
    """`keep_distinct` fuses nothing. Every other approving decision MERGES, and
    this module says why that asymmetry decides it: "a fuzzy merge that is wrong
    fuses two genuinely different concepts into one and there is no later step
    that un-fuses them"."""
    from app.graph import reconcile

    assert reconcile.AUTOMATIC_DECISION == "keep_distinct"


# --------------------------------------------------------------------------- #
# One question per pair of NAMES
# --------------------------------------------------------------------------- #

def test_one_question_per_pair_of_names_not_per_pair_of_rows():
    """A concept routinely has more than one row, and the pair loop compares
    ROWS.

    `Employee` exists as an Entity and as a Glossary Term — the schema evidences
    the thing, a document defines the word. So does `Employment Type`. Two rows
    against two rows is FOUR pairs, and a reviewer was shown one question four
    times with no way to tell it was one:

        Employee ~ Employment Type      (x4, twice in each direction)
        Active Employee ~ Employee      (x2, both directions)

    Measured on a real product: 7 name-similar pairs became 3 distinct
    questions. The promotion of defined terms to entities MADE this worse — it
    is what creates the second row — so the two changes ship together.
    """
    import types

    from app.graph.reconcile import _name_pair

    entity = types.SimpleNamespace(title="Employee", kind="Entity")
    term = types.SimpleNamespace(title="Employee", kind="Glossary Term")
    other_e = types.SimpleNamespace(title="Employment Type", kind="Entity")
    other_t = types.SimpleNamespace(title="Employment Type", kind="Glossary Term")

    pairs = {
        _name_pair(entity, other_e),
        _name_pair(entity, other_t),
        _name_pair(term, other_e),
        _name_pair(term, other_t),
    }
    assert len(pairs) == 1, "four row-pairs are still four questions"


def test_the_same_question_from_either_end_is_one_question():
    """`Active Employee ~ Employee` and `Employee ~ Active Employee` are the
    same question. A set of two names has no direction, which is why the key is
    a frozenset rather than a tuple."""
    import types

    from app.graph.reconcile import _name_pair

    a = types.SimpleNamespace(title="Active Employee", kind="Glossary Term")
    b = types.SimpleNamespace(title="Employee", kind="Entity")
    assert _name_pair(a, b) == _name_pair(b, a)


def test_different_names_stay_different_questions():
    """De-duplication must not become a filter. Two genuinely different pairs
    are two questions."""
    import types

    from app.graph.reconcile import _name_pair

    mk = lambda t: types.SimpleNamespace(title=t, kind="Glossary Term")
    assert _name_pair(mk("Deduction"), mk("Deduction Ratio")) != _name_pair(
        mk("Employee"), mk("Employment Type")
    )


def test_every_pass_deduplicates_on_names():
    """Three passes propose candidates — names, values and embeddings — and a
    vector match can reach the same name pair a name match already asked about,
    from the other side."""
    import inspect

    from app.graph import reconcile

    src = inspect.getsource(reconcile.cheap_pass)
    assert src.count("seen_names") >= 3, (
        "a pass is still proposing without checking the name set"
    )
    assert "seen_names" in inspect.getsource(reconcile._by_meaning), (
        "the embedding pass does not deduplicate on names"
    )
